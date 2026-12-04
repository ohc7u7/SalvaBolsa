"""Credenciales de retiro. Todas las escrituras usan la transacción del llamador.

emitir e invalidar requieren vecino y pedido bloqueados, en ese orden.
La verificación criptográfica no sustituye la consulta del jti activo en T16.
"""
import base64
import hashlib
import hmac
import os
import re
import secrets
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import jwt
from cryptography.exceptions import InvalidTag, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from psycopg.errors import UniqueViolation

from app.nucleo.errores import ErrorAPI
from . import auditoria, carrito, reloj


def error_interno():
    return ErrorAPI(500, 'ERROR_INTERNO', 'No se pudo completar la solicitud.')


def configuracion():
    try:
        privada = serialization.load_pem_private_key(
            os.environ['SALVABOLSA_QR_PRIVATE_KEY'].encode(), password=None)
        publica = serialization.load_pem_public_key(os.environ['SALVABOLSA_QR_PUBLIC_KEY'].encode())
        if (not isinstance(privada, ec.EllipticCurvePrivateKey)
                or not isinstance(publica, ec.EllipticCurvePublicKey)
                or not isinstance(privada.curve, ec.SECP256R1)
                or not isinstance(publica.curve, ec.SECP256R1)
                or privada.public_key().public_numbers() != publica.public_numbers()):
            raise ValueError()
        kid = os.getenv('SALVABOLSA_QR_KID', 'sb-qr-1')
        if not kid or len(kid) > 40 or not kid.isascii() or not kid.isprintable():
            raise ValueError()
        codificada = os.environ['SALVABOLSA_CODIGO_KEY']
        if not re.fullmatch(r'[A-Za-z0-9_-]{43}=?', codificada):
            raise ValueError()
        maestra = base64.b64decode(codificada.rstrip('=') + '=', altchars=b'-_', validate=True)
        if len(maestra) != 32:
            raise ValueError()
        buscar, cifrar = (HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
            info=info).derive(maestra) for info in (b'salvabolsa/retiro/hmac/v1', b'salvabolsa/retiro/aes/v1'))
        return privada, publica, kid, buscar, cifrar
    except (KeyError, ValueError, TypeError, UnsupportedAlgorithm):
        raise error_interno() from None


def huella(comercio_id, codigo, clave):
    return hmac.new(clave, UUID(str(comercio_id)).bytes + codigo.encode('ascii'), hashlib.sha256).digest()


def cifrar_codigo(identificador, codigo, clave):
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(clave).encrypt(nonce, codigo.encode('ascii'), str(identificador).encode('ascii'))


def descifrar_codigo(fila, clave):
    try:
        dato = bytes(fila['codigo_cifrado'])
        codigo = AESGCM(clave).decrypt(dato[:12], dato[12:], str(fila['id']).encode('ascii')).decode('ascii')
        if not re.fullmatch(r'[0-9]{6}', codigo):
            raise ValueError()
        return codigo
    except (InvalidTag, ValueError, TypeError):
        raise error_interno() from None


def firmar_qr(fila, config=None):
    privada, _, kid, _, _ = config or configuracion()
    if fila['clave_version'] != kid:
        raise error_interno()
    claims = dict(pid=str(fila['pedido_id']), cid=str(fila['comercio_id']), jti=str(fila['jti']),
        iat=int(fila['emitida_at'].timestamp()), exp=int(fila['expira_at'].timestamp()))
    return jwt.encode(claims, privada, algorithm='ES256', headers={'kid': kid})


def verificar_qr(token, *, comprobar_vencimiento=True):
    _, publica, kid, _, _ = configuracion()
    try:
        cabecera = jwt.get_unverified_header(token)
        if cabecera.get('alg') != 'ES256' or cabecera.get('kid') != kid:
            raise ValueError()
        claims = jwt.decode(token, publica, algorithms=['ES256'], options={
            'require': ['pid', 'cid', 'jti', 'iat', 'exp'], 'verify_exp': False})
        for campo in ('pid', 'cid', 'jti'):
            UUID(claims[campo])
        if (type(claims['iat']) is not int or type(claims['exp']) is not int
                or claims['exp'] <= claims['iat']):
            raise ValueError()
    except (jwt.InvalidTokenError, ValueError, TypeError, AttributeError, OverflowError):
        raise ErrorAPI(404, 'CREDENCIAL_NO_ENCONTRADA', 'Credencial inválida.') from None
    # Comprobar vencimiento después de validar firma y estructura.
    if comprobar_vencimiento and datetime.now(reloj.SANTIAGO).timestamp() >= claims['exp']:
        raise ErrorAPI(409, 'CREDENCIAL_VENCIDA', 'La credencial ha vencido.')
    return claims


def buscar_por_codigo(conn, comercio_id, codigo):
    _, _, _, clave, _ = configuracion()
    if not isinstance(codigo, str) or not re.fullmatch(r'[0-9]{6}', codigo):
        return None
    return conn.execute("""SELECT * FROM salvabolsa.credenciales_retiro
        WHERE comercio_id=%s AND codigo_hmac=%s AND invalidada_at IS NULL AND expira_at>%s""",
        (comercio_id, huella(comercio_id, codigo, clave), reloj.ahora(conn))).fetchone()


def auditar(conn, fila, accion, actor_tipo='SISTEMA'):
    auditoria.registrar(conn, actor_tipo=actor_tipo, accion=accion,
        entidad='credenciales_retiro', entidad_id=fila['id'],
        despues={'pedidoId': str(fila['pedido_id'])})


def invalidar(conn, pedido_id, instante, *, actor_tipo='SISTEMA'):
    """Requiere el pedido bloqueado; no confirma ni abre una transacción."""
    filas = conn.execute("""UPDATE salvabolsa.credenciales_retiro SET invalidada_at=%s
        WHERE pedido_id=%s AND invalidada_at IS NULL RETURNING *""", (instante, pedido_id)).fetchall()
    for fila in filas:
        auditar(conn, fila, 'CREDENCIAL_INVALIDADA', actor_tipo)


def comprobar_estado(pedido):
    if pedido['estado'] in ('RETIRADO', 'NO_RETIRADO'):
        raise ErrorAPI(409, 'PEDIDO_RESUELTO', 'Este pedido ya fue resuelto; elimina la credencial del dispositivo.')
    if pedido['estado'] != 'CONFIRMADO':
        raise ErrorAPI(409, 'TRANSICION_NO_PERMITIDA', 'El pedido no tiene pago confirmado.')


def emitir(conn, pedido, instante, *, actor_tipo='SISTEMA'):
    """Requiere vecino y pedido bloqueados por el llamador (T13)."""
    comprobar_estado(pedido)
    config = configuracion()
    anterior = conn.execute("""SELECT * FROM salvabolsa.credenciales_retiro
        WHERE pedido_id=%s ORDER BY (invalidada_at IS NULL) DESC, emitida_at DESC, id LIMIT 1""",
        (pedido['id'],)).fetchone()
    if (anterior and anterior['invalidada_at'] is None and instante < anterior['expira_at']
            and anterior['clave_version'] == config[2]):
        return anterior
    invalidar(conn, pedido['id'], instante, actor_tipo=actor_tipo)
    # Evitar bloquear credenciales que otra transacción está invalidando.
    vencidas = conn.execute("""WITH vencidas AS (
        SELECT id FROM salvabolsa.credenciales_retiro WHERE comercio_id=%s
        AND invalidada_at IS NULL AND expira_at<=%s ORDER BY id FOR UPDATE SKIP LOCKED)
        UPDATE salvabolsa.credenciales_retiro c SET invalidada_at=%s
        FROM vencidas v WHERE c.id=v.id RETURNING c.*""",
        (pedido['comercio_id'], instante, instante)).fetchall()
    for fila in vencidas:
        auditar(conn, fila, 'CREDENCIAL_INVALIDADA', actor_tipo)
    politica = conn.execute('SELECT vigencia_qr_min FROM salvabolsa.politicas_negocio WHERE id=%s',
        (pedido['politica_id'],)).fetchone()
    emitida = instante.replace(microsecond=0)
    expira = emitida + timedelta(minutes=politica['vigencia_qr_min'])
    for _ in range(20):
        identificador, jti = uuid4(), uuid4()
        codigo = f'{secrets.randbelow(1_000_000):06d}'
        try:
            # psycopg usa SAVEPOINT cuando ya existe la transacción del llamador.
            with conn.transaction():
                fila = conn.execute("""INSERT INTO salvabolsa.credenciales_retiro
                    (id,pedido_id,comercio_id,jti,codigo_hmac,codigo_cifrado,clave_version,emitida_at,expira_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                    (identificador, pedido['id'], pedido['comercio_id'], jti,
                     huella(pedido['comercio_id'], codigo, config[3]),
                     cifrar_codigo(identificador, codigo, config[4]), config[2], emitida, expira)).fetchone()
            break
        except UniqueViolation as exc:
            if exc.diag.constraint_name != 'ux_credenciales_retiro_codigo_activo':
                raise
    else:
        raise error_interno()
    auditar(conn, fila, 'CREDENCIAL_ROTADA' if anterior else 'CREDENCIAL_EMITIDA', actor_tipo)
    return fila


def vigente_o_rotar(conn, pedido_id, vecino_id=None, instante=None):
    referencia = conn.execute('SELECT vecino_id FROM salvabolsa.pedidos WHERE id=%s', (pedido_id,)).fetchone()
    if referencia is None:
        raise ErrorAPI(404, 'RECURSO_NO_ENCONTRADO', 'No se encontró el pedido.')
    if vecino_id is not None and referencia['vecino_id'] != vecino_id:
        raise ErrorAPI(403, 'RECURSO_AJENO', 'El pedido pertenece a otro vecino.')
    carrito.vecino_existente(conn, referencia['vecino_id'], bloquear=True)
    pedido = conn.execute('SELECT * FROM salvabolsa.pedidos WHERE id=%s FOR UPDATE', (pedido_id,)).fetchone()
    return emitir(conn, pedido, instante or reloj.ahora(conn))


def obtener(conn, pedido_id, vecino_id):
    fila = vigente_o_rotar(conn, pedido_id, vecino_id)
    config = configuracion()
    pedido = conn.execute("""SELECT p.*, c.nombre AS nombre_comercio, c.comuna
        FROM salvabolsa.pedidos p JOIN salvabolsa.comercios c ON c.id=p.comercio_id
        WHERE p.id=%s""", (pedido_id,)).fetchone()
    detalles = conn.execute("""SELECT d.*, r.bolsa_id, pub.nombre, pub.fin_at, cat.nombre AS categoria
        FROM salvabolsa.detalles_pedido d JOIN salvabolsa.reservas r ON r.detalle_id=d.id
        JOIN salvabolsa.publicaciones pub ON pub.id=d.publicacion_id
        JOIN salvabolsa.categorias cat ON cat.id=pub.categoria_id
        WHERE d.pedido_id=%s AND d.quitado_at IS NULL AND r.estado='ADJUDICADA' ORDER BY d.id""",
        (pedido_id,)).fetchall()
    return dict(credencialId=fila['id'], pedidoId=pedido_id, numeroPedido=pedido['numero'],
        qrToken=firmar_qr(fila, config), codigoRespaldo=descifrar_codigo(fila, config[4]),
        emitidaEn=carrito.local(fila['emitida_at']), expiraEn=carrito.local(fila['expira_at']),
        vigenciaSegundos=int((fila['expira_at'] - fila['emitida_at']).total_seconds()),
        comercio=dict(comercioId=pedido['comercio_id'], nombreComercial=pedido['nombre_comercio'],
            direccion=pedido['direccion_retiro_snapshot'],
            comuna={'Temuco': 'TEMUCO', 'Padre Las Casas': 'PADRE_LAS_CASAS'}[pedido['comuna']]),
        items=[carrito.presentar_item(d, retenido=False) for d in detalles],
        ventana=carrito.presentar_ventana(pedido, detalles), almacenamientoOffline=True,
        venceAntesDelLimiteRetiro=fila['expira_at'] < pedido['limite_retiro_at'])
