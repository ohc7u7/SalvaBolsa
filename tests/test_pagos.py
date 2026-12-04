from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from threading import Barrier, Lock
from unittest.mock import MagicMock
from uuid import UUID, NAMESPACE_URL, uuid4, uuid5

import psycopg
import pytest
import yaml
from fastapi.testclient import TestClient

from app.esquemas.pago import AceptacionesPreCompra, IniciarPagoRequest, SesionPago
from app.integraciones import pasarela
from app.main import app
from app.servicios import auditoria, pagos, reloj
from app.nucleo.errores import ErrorAPI
from test_carrito import AHORA, BASE as CARRITO, agregar, filas, pg

CUERPO = dict(aceptaciones={campo: True for campo in AceptacionesPreCompra.model_fields},
              urlRetorno='salvabolsa://pedidos/pago')


def ruta(pedido):
    return f'/api/v1/vecinos/me/pedidos/{pedido}/pago'


def pagar(pg, pedido, clave=None, cuerpo=None, headers=None):
    return pg['cliente'].post(ruta(pedido), json=CUERPO if cuerpo is None else cuerpo,
        headers=(pg['headers'] if headers is None else headers) | {'X-Idempotency-Key': str(clave or uuid4())})


@pytest.fixture
def cliente(monkeypatch):
    monkeypatch.setattr(psycopg, 'connect', MagicMock(side_effect=AssertionError('No debe conectar')))
    return TestClient(app)


@pytest.fixture
def pedido(pg, monkeypatch):
    monkeypatch.setenv('SALVABOLSA_PASARELA', 'simulador')
    monkeypatch.delenv('SALVABOLSA_PASARELA_URL', raising=False)
    res = agregar(pg, pg['publicar']())
    assert res.status_code == 201, res.text
    return res.json()['pedidos'][0]


def test_autorizacion(cliente, firmar):
    for headers, estado, codigo in [({}, 401, 'NO_AUTENTICADO'),
            (firmar(uuid4(), uuid4()), 403, 'ROL_NO_PERMITIDO')]:
        res = cliente.post(ruta(uuid4()), json=CUERPO, headers=headers)
        assert (res.status_code, res.json()['code']) == (estado, codigo)


@pytest.mark.parametrize('cambio', [{'extra': 1}, {'urlRetorno': 'ftp://example.test'},
    {'urlRetorno': 'https://'}, {'urlRetorno': '/relativa'}, {'urlRetorno': 'https://example.test/ espacio'},
    {'urlRetorno': 123}, {'aceptaciones': {}}, {'aceptaciones': CUERPO['aceptaciones'] | {'extra': True}},
    {'aceptaciones': CUERPO['aceptaciones'] | {'precioTotal': 'true'}}])
def test_forma_400(cliente, firmar, cambio):
    res = cliente.post(ruta(uuid4()), json=CUERPO | cambio,
        headers=firmar(uuid4(), rol='VECINO') | {'X-Idempotency-Key': str(uuid4())})
    assert res.status_code == 400 and res.json()['code'] == 'VALIDACION_ESQUEMA'


def test_clave_uuid_y_url_no_reflejada(cliente, firmar):
    headers = firmar(uuid4(), rol='VECINO')
    for clave in (None, 'mal'):
        res = cliente.post(ruta(uuid4()), json=CUERPO,
            headers=headers | ({'X-Idempotency-Key': clave} if clave else {}))
        assert res.status_code == 400
    headers['X-Idempotency-Key'] = str(uuid4())
    assert cliente.post(ruta('mal'), json=CUERPO, headers=headers).status_code == 400
    res = cliente.post(ruta(uuid4()), json=CUERPO | {'urlRetorno': 'ftp://example.test/?token=secreto'}, headers=headers)
    assert res.status_code == 400 and 'secreto' not in res.text


@pytest.mark.parametrize('url', ['https://example.test/retorno?a=1', 'http://localhost:8080/',
                                'salvabolsa://pedidos/pago', 'salvabolsa:pedido'])
def test_uri_valida(url):
    assert IniciarPagoRequest(**(CUERPO | {'urlRetorno': url})).urlRetorno == url


def test_contrato():
    contrato = yaml.safe_load(Path('docs/openapi.yaml').read_text(encoding='utf-8'))
    for modelo in (AceptacionesPreCompra, IniciarPagoRequest, SesionPago):
        assert set(modelo.model_fields) == set(contrato['components']['schemas'][modelo.__name__]['properties'])
    operacion = app.openapi()['paths'][ruta('{pedidoId}')]['post']
    assert operacion['operationId'] == 'iniciarPago' and '201' in operacion['responses']


def test_404_sin_bd(monkeypatch, firmar):
    conn = MagicMock()
    conn.__enter__.return_value = conn
    conn.execute.return_value.fetchone.return_value = None
    monkeypatch.setattr(psycopg, 'connect', lambda **kw: conn)
    res = TestClient(app).post(ruta(uuid4()), json=CUERPO,
        headers=firmar(uuid4(), rol='VECINO') | {'X-Idempotency-Key': str(uuid4())})
    assert res.status_code == 404 and res.json()['code'] == 'RECURSO_NO_ENCONTRADO'


@pytest.mark.parametrize('campo', list(AceptacionesPreCompra.model_fields))
def test_aceptacion_false_sin_bd(monkeypatch, campo):
    conn = MagicMock()
    conn.__enter__.return_value = conn
    monkeypatch.setattr(psycopg, 'connect', lambda **kw: conn)
    monkeypatch.setattr(pagos, 'bloquear', lambda *a: {})
    monkeypatch.setattr(pagos, 'registro_clave', lambda *a: None)
    monkeypatch.setattr(pagos, 'validar_pedido', lambda *a: None)
    monkeypatch.setattr(reloj, 'ahora', lambda c: AHORA)
    datos = deepcopy(CUERPO)
    datos['aceptaciones'][campo] = False
    with pytest.raises(ErrorAPI) as exc:
        pagos.preparar(uuid4(), uuid4(), IniciarPagoRequest(**datos), uuid4())
    assert (exc.value.estado, exc.value.codigo) == (422, 'CONDICIONES_NO_ACEPTADAS')
    assert exc.value.detalles == [{'campo': 'aceptaciones.' + campo, 'motivo': 'Debe ser true', 'valor': 'false'}]
    conn.execute.assert_not_called()


def test_pg_feliz_idempotencia_y_otro_cuerpo(pg, pedido):
    clave = uuid4()
    a = pagar(pg, pedido['pedidoId'], clave)
    assert a.status_code == 201, a.text
    sesion = SesionPago.model_validate(a.json())
    assert sesion.pedidoId == UUID(pedido['pedidoId']) and sesion.numeroPedido == pedido['numeroPedido']
    assert sesion.monto == pedido['total'] and type(a.json()['monto']) is int
    assert sesion.moneda == 'CLP' and sesion.estado == 'CREADA'
    assert sesion.expiraEn <= datetime.fromisoformat(pedido['retencionExpiraEn'])
    assert sesion.urlPago.endswith('/' + sesion.sesionPagoId)
    b = pagar(pg, pedido['pedidoId'], clave)
    assert b.status_code == 201 and b.json() == a.json() and b.headers['X-Idempotency-Replayed'] == 'true'
    conflicto = pagar(pg, pedido['pedidoId'], clave, CUERPO | {'urlRetorno': 'https://example.test/'})
    assert conflicto.status_code == 409 and conflicto.json()['code'] == 'IDEMPOTENCY_KEY_REUTILIZADA'
    assert pagar(pg, pedido['pedidoId']).json() == a.json()
    pago, = filas(pg, 'SELECT * FROM salvabolsa.pagos')
    assert pago['estado'] == 'PENDIENTE' and pago['sesion_externa_id'] == sesion.sesionPagoId
    assert pago['idempotencia'] == uuid5(NAMESPACE_URL, f"salvabolsa:pago:{pg['vecino']}:{clave}")
    operacion, = filas(pg, 'SELECT * FROM salvabolsa.operaciones_pasarela')
    assert (operacion['tipo'], operacion['estado'], operacion['proveedor']) == ('PAGO', 'ENVIADA', 'SIMULADOR')
    assert operacion['referencia_externa'] == sesion.sesionPagoId and operacion['reintentar_hasta'] == pago['vence_at']
    assert filas(pg, 'SELECT resultado FROM salvabolsa.intentos_pasarela') == [{'resultado': 'ACEPTADA'}]
    assert filas(pg, 'SELECT aceptacion_version,aceptacion_at FROM salvabolsa.pedidos') == [
        {'aceptacion_version': '1.0', 'aceptacion_at': AHORA}]
    assert CUERPO['urlRetorno'] not in str(filas(pg, 'SELECT * FROM salvabolsa.auditoria'))


def test_pg_ajeno_y_404(pg, pedido, firmar):
    otro = firmar(pg['nuevo_vecino'](), rol='VECINO')
    res = pagar(pg, pedido['pedidoId'], headers=otro)
    assert res.status_code == 403 and res.json()['code'] == 'RECURSO_AJENO'
    res = pagar(pg, uuid4())
    assert res.status_code == 404 and res.json()['code'] == 'RECURSO_NO_ENCONTRADO'


@pytest.mark.parametrize('campo', list(AceptacionesPreCompra.model_fields))
def test_pg_aceptaciones(pg, pedido, campo):
    datos = deepcopy(CUERPO)
    datos['aceptaciones'][campo] = False
    res = pagar(pg, pedido['pedidoId'], cuerpo=datos)
    assert res.status_code == 422 and res.json()['code'] == 'CONDICIONES_NO_ACEPTADAS'
    assert res.json()['details'] == [{'campo': 'aceptaciones.' + campo, 'motivo': 'Debe ser true', 'valor': 'false'}]
    assert filas(pg, 'SELECT id FROM salvabolsa.pagos') == []


@pytest.mark.parametrize('estado', ['ANULADO', 'CONFIRMADO'])
def test_pg_estado_invalido(pg, pedido, estado):
    filas(pg, 'UPDATE salvabolsa.pedidos SET estado=%s RETURNING id', (estado,))
    res = pagar(pg, pedido['pedidoId'])
    assert res.status_code == 409 and res.json()['code'] == 'TRANSICION_NO_PERMITIDA'
    assert filas(pg, 'SELECT id FROM salvabolsa.pagos') == []


def test_pg_retencion_vencida_exacta(pg, pedido, monkeypatch):
    monkeypatch.setattr(reloj, 'ahora', lambda c: datetime.fromisoformat(pedido['retencionExpiraEn']))
    res = pagar(pg, pedido['pedidoId'])
    assert res.status_code == 409 and res.json()['code'] == 'RETENCION_VENCIDA'
    assert filas(pg, 'SELECT id FROM salvabolsa.pagos') == []


@pytest.mark.parametrize('respuesta_perdida', [False, True])
def test_pg_caida_y_reintento(pg, pedido, monkeypatch, respuesta_perdida):
    real = pasarela.crear_sesion
    creadas = []
    def fallar(**kw):
        if respuesta_perdida:
            creadas.append(real(**kw))
        raise pasarela.ErrorPasarela('Detalle privado que no debe salir')
    monkeypatch.setattr(pasarela, 'crear_sesion', fallar)
    clave = uuid4()
    res = pagar(pg, pedido['pedidoId'], clave)
    assert res.status_code == 503 and res.json()['code'] == 'PASARELA_NO_DISPONIBLE'
    assert 'Detalle privado' not in res.text
    antes, = filas(pg, 'SELECT * FROM salvabolsa.pagos')
    assert antes['estado'] == 'CREADO'
    assert filas(pg, "SELECT estado_http FROM salvabolsa.idempotencia WHERE operacion='iniciarPago'") == [{'estado_http': None}]
    assert filas(pg, 'SELECT resultado FROM salvabolsa.intentos_pasarela') == [{'resultado': 'SIN_RESPUESTA'}]
    assert pagar(pg, pedido['pedidoId'], clave, CUERPO | {'urlRetorno': 'https://otro.test/'}).status_code == 409
    monkeypatch.setattr(pasarela, 'crear_sesion', real)
    res = pagar(pg, pedido['pedidoId'], clave)
    assert res.status_code == 201, res.text
    despues, = filas(pg, 'SELECT * FROM salvabolsa.pagos')
    assert despues['id'] == antes['id'] and despues['idempotencia'] == antes['idempotencia']
    if respuesta_perdida:
        assert res.json()['sesionPagoId'] == creadas[0].sesion_id
    assert filas(pg, 'SELECT resultado FROM salvabolsa.intentos_pasarela ORDER BY numero') == [
        {'resultado': 'SIN_RESPUESTA'}, {'resultado': 'ACEPTADA'}]


@pytest.mark.parametrize('estado', ['RECHAZADO', 'VENCIDO', 'APROBADO'])
def test_pg_pago_terminal(pg, pedido, estado):
    primero = pagar(pg, pedido['pedidoId'])
    assert primero.status_code == 201
    filas(pg, 'UPDATE salvabolsa.pagos SET estado=%s,aprobado_at=%s RETURNING id', (estado, AHORA if estado == 'APROBADO' else None))
    nuevo = pagar(pg, pedido['pedidoId'])
    if estado == 'APROBADO':
        assert nuevo.status_code == 409 and nuevo.json()['code'] == 'TRANSICION_NO_PERMITIDA'
        assert len(filas(pg, 'SELECT id FROM salvabolsa.pagos')) == 1
    else:
        assert nuevo.status_code == 201 and nuevo.json()['sesionPagoId'] != primero.json()['sesionPagoId']
        assert len(filas(pg, 'SELECT id FROM salvabolsa.pagos')) == 2


@pytest.mark.parametrize('misma_clave', [False, True])
def test_pg_dos_hilos_una_sesion_sin_bloqueos(pg, pedido, monkeypatch, misma_clave):
    barrera = Barrier(2)
    verificar = Lock()
    real = pasarela.crear_sesion
    sesiones = []
    def crear(**kw):
        # La otra petición debe poder terminar fase 1 mientras ésta espera.
        barrera.wait(timeout=8)
        with verificar, pg['conectar']() as conn:
            conn.execute('SELECT id FROM salvabolsa.vecinos WHERE id=%s FOR UPDATE NOWAIT', (pg['vecino'],))
            conn.execute('SELECT id FROM salvabolsa.pedidos WHERE id=%s FOR UPDATE NOWAIT', (pedido['pedidoId'],))
        barrera.wait(timeout=8)
        sesion = real(**kw)
        sesiones.append(sesion.sesion_id)
        return sesion
    monkeypatch.setattr(pasarela, 'crear_sesion', crear)
    clave = uuid4()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futuros = [pool.submit(pagar, pg, pedido['pedidoId'], clave),
                   pool.submit(pagar, pg, pedido['pedidoId'], clave if misma_clave else uuid4())]
        respuestas = [f.result(timeout=20) for f in futuros]
    assert [r.status_code for r in respuestas] == [201, 201]
    assert respuestas[0].json() == respuestas[1].json() and len(set(sesiones)) == 1
    assert len(filas(pg, 'SELECT id FROM salvabolsa.pagos')) == 1
    if misma_clave:
        assert sorted(r.headers.get('X-Idempotency-Replayed', 'false') for r in respuestas) == ['false', 'true']


@pytest.mark.parametrize('cambio', ['vence', 'vaciar'])
def test_pg_cambio_durante_pasarela_conserva_sesion(pg, pedido, monkeypatch, cambio):
    real = pasarela.crear_sesion
    def crear(**kw):
        with pg['conectar']() as conn:
            conn.execute('SELECT id FROM salvabolsa.pedidos WHERE id=%s FOR UPDATE NOWAIT', (pedido['pedidoId'],))
        if cambio == 'vence':
            monkeypatch.setattr(reloj, 'ahora', lambda c: datetime.fromisoformat(pedido['retencionExpiraEn']))
        else:
            assert pg['cliente'].delete(CARRITO, headers=pg['headers']).status_code == 204
        return real(**kw)
    monkeypatch.setattr(pasarela, 'crear_sesion', crear)
    clave = uuid4()
    res = pagar(pg, pedido['pedidoId'], clave)
    assert res.status_code == 409
    assert res.json()['code'] == ('RETENCION_VENCIDA' if cambio == 'vence' else 'TRANSICION_NO_PERMITIDA')
    pago, = filas(pg, 'SELECT * FROM salvabolsa.pagos')
    assert pago['estado'] == 'PENDIENTE' and pago['sesion_externa_id'].startswith('ps_')
    assert filas(pg, 'SELECT estado,referencia_externa FROM salvabolsa.operaciones_pasarela') == [
        {'estado': 'ENVIADA', 'referencia_externa': pago['sesion_externa_id']}]
    repetida = pagar(pg, pedido['pedidoId'], clave)
    assert repetida.status_code == 409 and repetida.json() == res.json()
    assert repetida.headers['X-Idempotency-Replayed'] == 'true'


@pytest.mark.parametrize('fase', [1, 3])
def test_pg_fallo_auditoria_revierte(pg, pedido, monkeypatch, fase):
    registrar = auditoria.registrar
    real = pasarela.crear_sesion
    def fallar(*a, **kw):
        raise RuntimeError('Fallo de auditoría')
    def crear(**kw):
        monkeypatch.setattr(auditoria, 'registrar', fallar)
        return real(**kw)
    monkeypatch.setattr(auditoria, 'registrar', fallar if fase == 1 else registrar)
    monkeypatch.setattr(pasarela, 'crear_sesion', crear)
    clave = uuid4()
    with pytest.raises(RuntimeError, match='Fallo de auditoría'):
        pagar(pg, pedido['pedidoId'], clave)
    if fase == 1:
        assert filas(pg, 'SELECT id FROM salvabolsa.pagos') == []
        assert filas(pg, 'SELECT id FROM salvabolsa.operaciones_pasarela') == []
        assert filas(pg, "SELECT clave FROM salvabolsa.idempotencia WHERE operacion='iniciarPago'") == []
        assert filas(pg, 'SELECT aceptacion_at FROM salvabolsa.pedidos') == [{'aceptacion_at': None}]
    else:
        assert filas(pg, 'SELECT estado,sesion_externa_id FROM salvabolsa.pagos') == [{'estado': 'CREADO', 'sesion_externa_id': None}]
        assert filas(pg, 'SELECT estado FROM salvabolsa.operaciones_pasarela') == [{'estado': 'PENDIENTE'}]
        assert filas(pg, 'SELECT resultado FROM salvabolsa.intentos_pasarela') == [{'resultado': 'EN_CURSO'}]
        monkeypatch.setattr(auditoria, 'registrar', registrar)
        monkeypatch.setattr(pasarela, 'crear_sesion', real)
        assert pagar(pg, pedido['pedidoId'], clave).status_code == 201
        assert len(filas(pg, 'SELECT id FROM salvabolsa.pagos')) == 1
