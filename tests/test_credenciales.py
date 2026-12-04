import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from threading import Barrier
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import jwt
import psycopg
import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from app.esquemas_credencial import CredencialRetiro
from app.main import app
from app.servicios import auditoria, credenciales as servicio, reloj
from app.nucleo.errores import ErrorAPI
from test_carrito import AHORA, agregar, filas, pg


def ruta(pedido):
    return f'/api/v1/vecinos/me/pedidos/{pedido}/credencial'


@pytest.fixture
def claves(monkeypatch):
    privada = ec.generate_private_key(ec.SECP256R1())
    monkeypatch.setenv('SALVABOLSA_QR_PRIVATE_KEY', privada.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()).decode())
    monkeypatch.setenv('SALVABOLSA_QR_PUBLIC_KEY', privada.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode())
    monkeypatch.setenv('SALVABOLSA_CODIGO_KEY', base64.urlsafe_b64encode(bytes(range(32))).decode())
    monkeypatch.delenv('SALVABOLSA_QR_KID', raising=False)
    return servicio.configuracion()


def credencial(claves):
    instante = datetime.now(reloj.SANTIAGO).replace(microsecond=0) - timedelta(seconds=1)
    fila = dict(id=uuid4(), pedido_id=uuid4(), comercio_id=uuid4(), jti=uuid4(),
        emitida_at=instante, expira_at=instante + timedelta(hours=3),
        invalidada_at=None, clave_version=claves[2])
    fila['codigo_cifrado'] = servicio.cifrar_codigo(fila['id'], '000007', claves[4])
    return fila


def test_qr_claims_y_claves_separadas(claves):
    fila = credencial(claves)
    token = servicio.firmar_qr(fila)
    claims = servicio.verificar_qr(token)
    assert set(claims) == {'pid', 'cid', 'jti', 'iat', 'exp'}
    assert claims['pid'] == str(fila['pedido_id'])
    assert claims['cid'] == str(fila['comercio_id'])
    assert claims['jti'] == str(fila['jti'])
    assert claims['exp'] - claims['iat'] == 10800
    assert jwt.get_unverified_header(token)['kid'] == fila['clave_version'] == 'sb-qr-1'
    assert claves[3] != claves[4]
    assert servicio.descifrar_codigo(fila, claves[4]) == '000007'
    assert servicio.huella(uuid4(), '000007', claves[3]) != servicio.huella(uuid4(), '000007', claves[3])


@pytest.mark.parametrize('cambio', ['firma', 'pid', 'cid', 'jti', 'iat', 'exp', 'none', 'HS256',
    'kid', 'otra_clave', 'tipo_pid', 'tipo_iat', 'tipo_exp', 'intervalo', 'futuro', 'ilegible'])
def test_qr_rechaza_manipulaciones(claves, cambio):
    claims = servicio.verificar_qr(servicio.firmar_qr(credencial(claves)))
    cabecera = {'kid': claves[2]}
    privada, algoritmo = claves[0], 'ES256'
    if cambio in claims:
        del claims[cambio]
    elif cambio.startswith('tipo_'):
        campo = cambio[5:]
        claims[campo] = 123 if campo == 'pid' else str(claims[campo])
    elif cambio == 'intervalo':
        claims['exp'] = claims['iat']
    elif cambio == 'futuro':
        claims['iat'] += 60
    elif cambio == 'kid':
        cabecera['kid'] = 'otra'
    elif cambio == 'otra_clave':
        privada = ec.generate_private_key(ec.SECP256R1())
    elif cambio in ('none', 'HS256'):
        algoritmo = cambio
        privada = None if cambio == 'none' else b'x' * 32
    token = jwt.encode(claims, privada, algorithm=algoritmo, headers=cabecera)
    if cambio == 'firma':
        partes = token.split('.')
        partes[2] = ('A' if partes[2][0] != 'A' else 'B') + partes[2][1:]
        token = '.'.join(partes)
    elif cambio == 'ilegible':
        token = 'no-es-un-token'
    with pytest.raises(ErrorAPI) as exc:
        servicio.verificar_qr(token)
    assert (exc.value.estado, exc.value.codigo) == (404, 'CREDENCIAL_NO_ENCONTRADA')
    assert token not in exc.value.mensaje


def test_qr_login_y_vencido(claves, firmar):
    login = firmar(uuid4(), rol='VECINO')['Authorization'].split()[1]
    with pytest.raises(ErrorAPI) as exc:
        servicio.verificar_qr(login)
    assert exc.value.codigo == 'CREDENCIAL_NO_ENCONTRADA'
    fila = credencial(claves)
    fila['emitida_at'] -= timedelta(hours=4)
    fila['expira_at'] -= timedelta(hours=4)
    with pytest.raises(ErrorAPI) as exc:
        servicio.verificar_qr(servicio.firmar_qr(fila))
    assert exc.value.codigo == 'CREDENCIAL_VENCIDA'


def test_qr_vence_exactamente(claves, monkeypatch):
    fila = credencial(claves)
    token = servicio.firmar_qr(fila)
    class FechaPrueba(datetime):
        instante = fila['expira_at'] - timedelta(microseconds=1)

        @classmethod
        def now(cls, tz=None):
            return cls.instante

    monkeypatch.setattr(servicio, 'datetime', FechaPrueba)
    assert servicio.verificar_qr(token)['jti'] == str(fila['jti'])
    FechaPrueba.instante = fila['expira_at']
    with pytest.raises(ErrorAPI) as exc:
        servicio.verificar_qr(token)
    assert exc.value.codigo == 'CREDENCIAL_VENCIDA'


@pytest.mark.parametrize('cambio', ['cifrado', 'aad', 'nonce'])
def test_cifrado_autenticado(claves, cambio):
    fila = credencial(claves)
    if cambio == 'aad':
        fila['id'] = uuid4()
    else:
        dato = bytearray(fila['codigo_cifrado'])
        dato[0 if cambio == 'nonce' else -1] ^= 1
        fila['codigo_cifrado'] = bytes(dato)
    with pytest.raises(ErrorAPI) as exc:
        servicio.descifrar_codigo(fila, claves[4])
    assert exc.value.codigo == 'ERROR_INTERNO'


@pytest.mark.parametrize('variable', ['QR_PRIVATE_KEY', 'QR_PUBLIC_KEY', 'CODIGO_KEY'])
@pytest.mark.parametrize('valor', [None, '', 'material-no-valido'])
def test_configuracion_invalida(claves, monkeypatch, variable, valor):
    nombre = 'SALVABOLSA_' + variable
    if valor is None:
        monkeypatch.delenv(nombre)
    else:
        monkeypatch.setenv(nombre, valor)
    with pytest.raises(ErrorAPI) as exc:
        servicio.configuracion()
    assert (exc.value.estado, exc.value.codigo, exc.value.detalles) == (500, 'ERROR_INTERNO', [])
    assert 'material-no-valido' not in exc.value.mensaje


@pytest.mark.parametrize('kid', ['', 'x' * 41, 'clave\n', 'versión'])
def test_kid_invalido(claves, monkeypatch, kid):
    monkeypatch.setenv('SALVABOLSA_QR_KID', kid)
    with pytest.raises(ErrorAPI) as exc:
        servicio.configuracion()
    assert exc.value.codigo == 'ERROR_INTERNO'


def test_kid_configurado(claves, monkeypatch):
    monkeypatch.setenv('SALVABOLSA_QR_KID', 'retiro-2')
    fila = credencial(servicio.configuracion())
    token = servicio.firmar_qr(fila)
    assert jwt.get_unverified_header(token)['kid'] == 'retiro-2'
    assert servicio.verificar_qr(token)['jti'] == str(fila['jti'])


def test_configuracion_curva_y_par(claves, monkeypatch):
    for curva in (ec.SECP256R1(), ec.SECP384R1()):
        otra = ec.generate_private_key(curva)
        monkeypatch.setenv('SALVABOLSA_QR_PUBLIC_KEY', otra.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode())
        with pytest.raises(ErrorAPI):
            servicio.configuracion()


def test_configuracion_rechaza_par_curva_incorrecta(claves, monkeypatch):
    otra = ec.generate_private_key(ec.SECP384R1())
    monkeypatch.setenv('SALVABOLSA_QR_PRIVATE_KEY', otra.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()).decode())
    monkeypatch.setenv('SALVABOLSA_QR_PUBLIC_KEY', otra.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode())
    with pytest.raises(ErrorAPI) as exc:
        servicio.configuracion()
    assert exc.value.codigo == 'ERROR_INTERNO'


def test_contrato():
    contrato = yaml.safe_load(Path('docs/openapi.yaml').read_text(encoding='utf-8'))
    assert set(CredencialRetiro.model_fields) == set(contrato['components']['schemas']['CredencialRetiro']['properties'])
    assert app.openapi()['paths'][ruta('{pedidoId}')]['get']['operationId'] == 'obtenerCredencialRetiro'


@pytest.fixture
def conexion(monkeypatch):
    conn = MagicMock()
    conn.__enter__.return_value = conn
    monkeypatch.setattr(psycopg, 'connect', lambda **kwargs: conn)
    return conn


def test_http_autorizacion_y_uuid(monkeypatch, firmar):
    conectar = MagicMock(side_effect=AssertionError('No debe conectar'))
    monkeypatch.setattr(psycopg, 'connect', conectar)
    cliente = TestClient(app)
    assert cliente.get(ruta(uuid4())).status_code == 401
    assert cliente.get(ruta(uuid4()), headers=firmar(uuid4(), uuid4())).status_code == 403
    assert cliente.get(ruta('mal'), headers=firmar(uuid4(), rol='VECINO')).status_code == 400
    conectar.assert_not_called()


def test_http_ajeno_y_404(conexion, firmar):
    headers = firmar(uuid4(), rol='VECINO')
    conexion.execute.return_value.fetchone.return_value = None
    assert TestClient(app).get(ruta(uuid4()), headers=headers).status_code == 404
    conexion.execute.return_value.fetchone.return_value = {'vecino_id': uuid4()}
    respuesta = TestClient(app).get(ruta(uuid4()), headers=headers)
    assert respuesta.status_code == 403 and respuesta.json()['code'] == 'RECURSO_AJENO'


@pytest.mark.parametrize('estado,codigo', [('RETIRADO', 'PEDIDO_RESUELTO'), ('NO_RETIRADO', 'PEDIDO_RESUELTO'),
    ('EN_CARRITO', 'TRANSICION_NO_PERMITIDA'), ('ANULADO', 'TRANSICION_NO_PERMITIDA'),
    ('CANCELADO_REEMBOLSO', 'TRANSICION_NO_PERMITIDA')])
def test_http_estados(conexion, firmar, estado, codigo):
    vecino = uuid4()
    conexion.execute.return_value.fetchone.side_effect = [dict(vecino_id=vecino), dict(id=vecino), dict(estado=estado)]
    respuesta = TestClient(app).get(ruta(uuid4()), headers=firmar(vecino, rol='VECINO'))
    assert respuesta.status_code == 409 and respuesta.json()['code'] == codigo


def test_http_sin_configuracion(conexion, firmar, monkeypatch):
    vecino = uuid4()
    monkeypatch.delenv('SALVABOLSA_QR_PRIVATE_KEY', raising=False)
    conexion.execute.return_value.fetchone.side_effect = [dict(vecino_id=vecino), dict(id=vecino), dict(estado='CONFIRMADO')]
    respuesta = TestClient(app).get(ruta(uuid4()), headers=firmar(vecino, rol='VECINO'))
    assert respuesta.status_code == 500 and respuesta.json()['code'] == 'ERROR_INTERNO'


@pytest.mark.parametrize('antes', [True, False])
def test_http_feliz_contrato_y_encabezado(claves, conexion, firmar, monkeypatch, antes):
    fila = credencial(claves)
    monkeypatch.setattr(servicio, 'vigente_o_rotar', lambda *args: fila)
    pedido = dict(numero='P-20261203-0001', comercio_id=fila['comercio_id'], nombre_comercio='Local',
        direccion_retiro_snapshot='Dirección', comuna='Temuco', inicio_retiro_at=fila['emitida_at'],
        limite_retiro_at=fila['expira_at'] + timedelta(seconds=1 if antes else 0),
        cierre_at=fila['expira_at'] + timedelta(hours=1))
    detalle = dict(id=uuid4(), bolsa_id=uuid4(), publicacion_id=uuid4(), categoria='Abarrotes',
        nombre='Bolsa', precio_clp=1000, valor_minimo_clp=3000, fin_at=fila['expira_at'])
    conexion.execute.return_value.fetchone.return_value = pedido
    conexion.execute.return_value.fetchall.return_value = [detalle]
    respuesta = TestClient(app).get(ruta(fila['pedido_id']), headers=firmar(uuid4(), rol='VECINO'))
    assert respuesta.status_code == 200
    assert respuesta.headers['Cache-Control'] == 'no-store'
    datos = respuesta.json()
    assert set(datos) == set(CredencialRetiro.model_fields)
    assert datos['codigoRespaldo'] == '000007' and datos['almacenamientoOffline'] is True
    assert datos['venceAntesDelLimiteRetiro'] is antes
    assert datos['items'][0]['precioRemate'] == 1000
    assert datos['items'][0]['estadoBolsa'] == 'RESERVADA'
    assert servicio.verificar_qr(datos['qrToken'])['pid'] == str(fila['pedido_id'])


def confirmar(pg, *, local=None, vecino=None):
    headers = pg['headers'] if vecino is None else vecino[1]
    resultado = agregar(pg, pg['publicar'](local=local), headers=headers)
    assert resultado.status_code == 201
    pid = UUID(resultado.json()['pedidos'][0]['pedidoId'])
    with pg['conectar']() as conn:
        conn.execute("UPDATE salvabolsa.pedidos SET estado='CONFIRMADO' WHERE id=%s", (pid,))
        conn.execute("""UPDATE salvabolsa.reservas r SET estado='ADJUDICADA'
            FROM salvabolsa.detalles_pedido d WHERE r.detalle_id=d.id AND d.pedido_id=%s""", (pid,))
    return pid


def leer(pg, pid):
    return pg['cliente'].get(ruta(pid), headers=pg['headers'])


def test_pg_misma_credencial_y_rotacion_exacta(pg, claves, monkeypatch):
    pid = confirmar(pg)
    primero = leer(pg, pid)
    assert primero.status_code == 200 and primero.headers['Cache-Control'] == 'no-store'
    uno, dos = primero.json(), leer(pg, pid).json()
    assert uno['credencialId'] == dos['credencialId'] and uno['codigoRespaldo'] == dos['codigoRespaldo']
    assert jwt.decode(uno['qrToken'], options={'verify_signature': False}) == jwt.decode(dos['qrToken'], options={'verify_signature': False})
    expira = datetime.fromisoformat(uno['expiraEn'])
    monkeypatch.setattr(reloj, 'ahora', lambda c: expira - timedelta(microseconds=1))
    assert leer(pg, pid).json()['credencialId'] == uno['credencialId']
    monkeypatch.setattr(reloj, 'ahora', lambda c: expira)
    tres = leer(pg, pid).json()
    assert tres['credencialId'] != uno['credencialId']
    guardadas = filas(pg, 'SELECT * FROM salvabolsa.credenciales_retiro WHERE pedido_id=%s ORDER BY emitida_at', (pid,))
    assert guardadas[0]['invalidada_at'] == expira
    assert guardadas[0]['jti'] != guardadas[1]['jti']
    assert sum(f['invalidada_at'] is None for f in guardadas) == 1
    assert uno['codigoRespaldo'].encode() not in bytes(guardadas[0]['codigo_cifrado'])
    assert len(guardadas[0]['codigo_hmac']) == 32
    registros = filas(pg, "SELECT accion FROM salvabolsa.auditoria WHERE entidad='credenciales_retiro' ORDER BY creado_at")
    assert sorted(r['accion'] for r in registros) == [
        'CREDENCIAL_EMITIDA', 'CREDENCIAL_INVALIDADA', 'CREDENCIAL_ROTADA']
    with pg['conectar']() as conn:
        encontrada = servicio.buscar_por_codigo(conn, guardadas[0]['comercio_id'], uno['codigoRespaldo'])
        assert encontrada is None or encontrada['id'] != guardadas[0]['id']


def test_pg_rotacion_por_cambio_de_kid(pg, claves, monkeypatch):
    monkeypatch.setenv('SALVABOLSA_QR_KID', 'sb-qr-1')
    codigos = iter([7, 8])
    monkeypatch.setattr(servicio.secrets, 'randbelow', lambda n: next(codigos))
    pid = confirmar(pg)
    primera = leer(pg, pid)
    assert primera.status_code == 200
    anterior = primera.json()
    assert jwt.get_unverified_header(anterior['qrToken'])['kid'] == 'sb-qr-1'

    monkeypatch.setenv('SALVABOLSA_QR_KID', 'sb-qr-2')
    respuesta = leer(pg, pid)
    assert respuesta.status_code == 200
    nueva = respuesta.json()
    assert nueva['credencialId'] != anterior['credencialId']
    assert jwt.get_unverified_header(nueva['qrToken'])['kid'] == 'sb-qr-2'
    guardada = filas(pg, 'SELECT * FROM salvabolsa.credenciales_retiro WHERE id=%s',
        (UUID(anterior['credencialId']),))[0]
    assert guardada['invalidada_at'] is not None
    with pg['conectar']() as conn:
        assert servicio.buscar_por_codigo(conn, guardada['comercio_id'], anterior['codigoRespaldo']) is None
    registros = filas(pg, "SELECT accion FROM salvabolsa.auditoria WHERE entidad='credenciales_retiro'")
    assert sorted(r['accion'] for r in registros) == [
        'CREDENCIAL_EMITIDA', 'CREDENCIAL_INVALIDADA', 'CREDENCIAL_ROTADA']


def test_pg_rotaciones_simultaneas(pg, claves, monkeypatch):
    pid = confirmar(pg)
    primera = leer(pg, pid).json()
    monkeypatch.setattr(reloj, 'ahora', lambda c: datetime.fromisoformat(primera['expiraEn']))
    barrera = Barrier(2)
    def rotar():
        barrera.wait(timeout=10)
        with pg['conectar']() as conn:
            return servicio.vigente_o_rotar(conn, pid, pg['vecino'])
    with ThreadPoolExecutor(max_workers=2) as ejecutor:
        resultados = list(ejecutor.map(lambda _: rotar(), range(2)))
    assert resultados[0]['id'] == resultados[1]['id']
    assert len(filas(pg, 'SELECT id FROM salvabolsa.credenciales_retiro WHERE pedido_id=%s AND invalidada_at IS NULL', (pid,))) == 1


def test_pg_colision_ceros_y_reutilizar_vencido(pg, claves, monkeypatch):
    monkeypatch.setattr(servicio.secrets, 'randbelow', lambda n: 7)
    primero = confirmar(pg)
    uno = leer(pg, primero).json()
    assert uno['codigoRespaldo'] == '000007'
    segundo = confirmar(pg)
    intentos = iter([7, 8])
    monkeypatch.setattr(servicio.secrets, 'randbelow', lambda n: next(intentos))
    assert leer(pg, segundo).json()['codigoRespaldo'] == '000008'
    tercero = confirmar(pg)
    monkeypatch.setattr(servicio.secrets, 'randbelow', lambda n: 7)
    monkeypatch.setattr(reloj, 'ahora', lambda c: datetime.fromisoformat(uno['expiraEn']))
    assert leer(pg, tercero).json()['codigoRespaldo'] == '000007'
    assert filas(pg, 'SELECT invalidada_at FROM salvabolsa.credenciales_retiro WHERE pedido_id=%s', (primero,))[0]['invalidada_at'] is not None


def test_pg_mismo_codigo_dos_comercios(pg, claves, monkeypatch):
    monkeypatch.setattr(servicio.secrets, 'randbelow', lambda n: 42)
    primero = confirmar(pg)
    segundo = confirmar(pg, local=pg['nuevo_comercio']())
    assert leer(pg, primero).json()['codigoRespaldo'] == leer(pg, segundo).json()['codigoRespaldo'] == '000042'
    guardadas = filas(pg, 'SELECT * FROM salvabolsa.credenciales_retiro')
    assert guardadas[0]['codigo_hmac'] != guardadas[1]['codigo_hmac']
    with pg['conectar']() as conn:
        for fila in guardadas:
            assert servicio.buscar_por_codigo(conn, fila['comercio_id'], '000042')['id'] == fila['id']
        assert servicio.buscar_por_codigo(conn, uuid4(), '000042') is None


@pytest.mark.parametrize('rotar', [False, True])
def test_pg_auditoria_revierte(pg, claves, monkeypatch, rotar):
    pid = confirmar(pg)
    if rotar:
        primera = leer(pg, pid).json()
        monkeypatch.setattr(reloj, 'ahora', lambda c: datetime.fromisoformat(primera['expiraEn']))
    anteriores = filas(pg, 'SELECT * FROM salvabolsa.credenciales_retiro WHERE pedido_id=%s', (pid,))
    registrar = auditoria.registrar
    def fallar(*args, **kwargs):
        if kwargs['accion'] in ('CREDENCIAL_EMITIDA', 'CREDENCIAL_ROTADA'):
            raise RuntimeError('Auditoría no disponible')
        return registrar(*args, **kwargs)
    monkeypatch.setattr(auditoria, 'registrar', fallar)
    with pytest.raises(RuntimeError):
        leer(pg, pid)
    assert filas(pg, 'SELECT * FROM salvabolsa.credenciales_retiro WHERE pedido_id=%s', (pid,)) == anteriores


def test_pg_veinte_colisiones_revierten(pg, claves, monkeypatch):
    monkeypatch.setattr(servicio.secrets, 'randbelow', lambda n: 1)
    primero = confirmar(pg)
    assert leer(pg, primero).status_code == 200
    segundo = confirmar(pg)
    generar = MagicMock(return_value=1)
    monkeypatch.setattr(servicio.secrets, 'randbelow', generar)
    resultado = leer(pg, segundo)
    assert resultado.status_code == 500 and resultado.json()['code'] == 'ERROR_INTERNO'
    assert generar.call_count == 20
    assert filas(pg, 'SELECT id FROM salvabolsa.credenciales_retiro WHERE pedido_id=%s', (segundo,)) == []


def test_pg_invalidar_y_auditoria_sin_secretos(pg, claves):
    pid = confirmar(pg)
    datos = leer(pg, pid).json()
    with pg['conectar']() as conn:
        conn.execute('SELECT id FROM salvabolsa.vecinos WHERE id=%s FOR UPDATE', (pg['vecino'],))
        conn.execute('SELECT id FROM salvabolsa.pedidos WHERE id=%s FOR UPDATE', (pid,))
        servicio.invalidar(conn, pid, AHORA)
        assert servicio.buscar_por_codigo(conn, UUID(datos['comercio']['comercioId']), datos['codigoRespaldo']) is None
    registros = filas(pg, "SELECT * FROM salvabolsa.auditoria WHERE entidad='credenciales_retiro'")
    assert {r['accion'] for r in registros} == {'CREDENCIAL_EMITIDA', 'CREDENCIAL_INVALIDADA'}
    assert datos['codigoRespaldo'] not in str(registros) and datos['qrToken'] not in str(registros)
    nueva = leer(pg, pid).json()
    assert nueva['credencialId'] != datos['credencialId']
    assert leer(pg, pid).json()['credencialId'] == nueva['credencialId']


@pytest.mark.parametrize('minutos', [1, 180])
def test_pg_politica_del_pedido_y_limite(pg, claves, minutos):
    pid = confirmar(pg)
    with pg['conectar']() as conn:
        politica = conn.execute("""INSERT INTO salvabolsa.politicas_negocio
            (vigente_desde,vigencia_qr_min,regla_credencial_comercial)
            VALUES (%s,%s,'^[0-9]{4,10}$') RETURNING id""", (AHORA, minutos)).fetchone()['id']
        conn.execute('UPDATE salvabolsa.pedidos SET politica_id=%s WHERE id=%s', (politica, pid))
    resultado = leer(pg, pid).json()
    assert resultado['vigenciaSegundos'] == minutos * 60
    assert datetime.fromisoformat(resultado['expiraEn']) == AHORA + timedelta(minutes=minutos)
    assert resultado['venceAntesDelLimiteRetiro'] is (minutos == 1)


def test_pg_confirmado_pasado_limite(pg, claves, monkeypatch):
    pid = confirmar(pg)
    monkeypatch.setattr(reloj, 'ahora', lambda c: AHORA + timedelta(hours=6))
    assert leer(pg, pid).status_code == 200
