"""Cifrado compartido por el registro de cuentas y el retiro de fondos."""
import base64
import json
import os
import re
import secrets
from uuid import uuid4

from cryptography.exceptions import InvalidTag, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.nucleo.errores import ErrorAPI
from app.repositorios import cuentas_abono as repo
from app.repositorios import retiros_fondos as repo_retiros
from . import estados, rut


def error_interno():
    return ErrorAPI(500, 'ERROR_INTERNO', 'No se pudo completar la solicitud.')


def configuracion():
    try:
        kid = os.getenv('SALVABOLSA_CUENTA_ABONO_KID', 'ca-1')
        if not kid or len(kid) > 40 or not kid.isascii() or not kid.isprintable():
            raise ValueError()
        codificada = os.environ['SALVABOLSA_CUENTA_ABONO_KEY']
        if not re.fullmatch(r'[A-Za-z0-9_-]{43}=?', codificada):
            raise ValueError()
        maestra = base64.b64decode(codificada.rstrip('=') + '=', altchars=b'-_', validate=True)
        if len(maestra) != 32:
            raise ValueError()
        clave = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                     info=b'salvabolsa/cuenta-abono/aes/v1').derive(maestra)
        return kid, clave
    except (KeyError, ValueError, TypeError, UnsupportedAlgorithm):
        raise error_interno() from None


def validar(datos):
    """Datos a cifrar, con el RUT del titular en forma canónica."""
    try:
        rut_titular = rut.normalizar(datos.rutTitular)
    except ValueError:
        raise ErrorAPI(422, 'RUT_INVALIDO', 'El RUT del titular no es válido',
                       [dict(campo='rutTitular', motivo='Dígito verificador incorrecto', valor='')]) from None
    return datos.model_dump() | {'rutTitular': rut_titular}


def cifrar(identificador, datos):
    _, clave = configuracion()
    nonce = secrets.token_bytes(12)
    contenido = json.dumps(datos, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
    return nonce + AESGCM(clave).encrypt(nonce, contenido, str(identificador).encode('utf-8'))


def descifrar(fila):
    kid, clave = configuracion()
    try:
        if fila['clave_version'] != kid:
            raise ValueError()
        contenido = bytes(fila['datos_cifrados'])
        datos = json.loads(AESGCM(clave).decrypt(contenido[:12], contenido[12:],
                           str(fila['id']).encode('utf-8')).decode('utf-8'))
        if not isinstance(datos, dict) or any(not isinstance(datos.get(campo), str)
                for campo in ('titular', 'rutTitular', 'banco', 'tipoCuenta', 'numeroCuenta')):
            raise ValueError()
        return datos
    except (InvalidTag, KeyError, ValueError, TypeError, UnicodeError):
        raise error_interno() from None


def restriccion(conn, comercio_id):
    """Solo cambiar la cuenta se restringe; registrar la primera siempre se permite."""
    curso = repo_retiros.en_curso(conn, comercio_id)
    if curso:
        raise ErrorAPI(409, 'CAMBIO_RESTRINGIDO',
                       'No puedes cambiar la cuenta de abono mientras hay un retiro de fondos en curso',
                       [dict(campo='cuentaAbono', motivo='Retiro de fondos EN_TRANSFERENCIA', valor=str(curso['id']))])
    pendientes = repo.pedidos_pendientes(conn, comercio_id)
    if pendientes:
        raise ErrorAPI(409, 'CAMBIO_RESTRINGIDO',
                       'No puedes cambiar la cuenta de abono mientras tengas pedidos pendientes de retiro',
                       [dict(campo='cuentaAbono', motivo='Pedidos pendientes de retiro', valor=str(pendientes))])


def registrar(conn, comercio_id, datos):
    """Registra la cuenta activa del comercio; el bloqueo del comercio serializa los cambios."""
    datos = validar(datos)
    if repo_retiros.comercio(conn, comercio_id, bloquear=True) is None:
        raise ErrorAPI(404, 'RECURSO_NO_ENCONTRADO', 'No se encontró el comercio.')
    anterior = repo.activa(conn, comercio_id)
    if anterior is not None:
        restriccion(conn, comercio_id)
        # La fila anterior se conserva: los retiros ya solicitados apuntan a ella.
        repo.desactivar(conn, anterior['id'])
        estados.auditar(conn, 'cuentas_abono', anterior['id'], 'ACTIVA', 'DESACTIVADA', actor_tipo='COMERCIO')
    identificador = uuid4()
    fila = repo.insertar(conn, identificador, comercio_id, cifrar(identificador, datos),
                         configuracion()[0], datos['numeroCuenta'][-4:])
    estados.auditar(conn, 'cuentas_abono', identificador, None, 'ACTIVA', actor_tipo='COMERCIO')
    return enmascarada(fila)


def enmascarada(fila):
    datos = descifrar(fila)
    return dict(titular=datos['titular'], banco=datos['banco'], tipoCuenta=datos['tipoCuenta'],
                numeroEnmascarado='****' + fila['ultimos_4'])
