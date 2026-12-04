import hashlib
import hmac
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import MagicMock
from uuid import uuid4

import psycopg
import pytest
import yaml
from fastapi.testclient import TestClient

from app.main import app
from app.servicios import auditoria, credenciales, estados, eventos_pago, reembolsos, reloj
from test_carrito import AHORA, BASE, agregar, filas, pg
from test_credenciales import claves
from test_pagos import pagar

RUTA = '/api/v1/webhooks/pasarela/pagos'
SECRETO = 'secreto-exclusivo-de-prueba'
CUERPO = dict(eventId='evt_prueba', tipo='PAGO_APROBADO', ocurridoEn=AHORA.isoformat(),
              sesionPagoId='ps_prueba', numeroPedido='P-prueba', monto=2990, moneda='CLP')


def firma(cuerpo, t=None):
    t = str(int(time.time()) if t is None else t)
    digest = hmac.new(SECRETO.encode(), t.encode() + b'.' + cuerpo, hashlib.sha256).hexdigest()
    return f't={t},v1={digest}'


def enviar(cliente, datos):
    cuerpo = json.dumps(datos).encode()
    return cliente.post(RUTA, content=cuerpo, headers={'X-Gateway-Signature': firma(cuerpo)})


@pytest.fixture
def cliente(monkeypatch):
    monkeypatch.setenv('SALVABOLSA_PASARELA_SECRETO', SECRETO)
    monkeypatch.setattr(psycopg, 'connect', MagicMock(side_effect=AssertionError('No debe conectar')))
    return TestClient(app)


@pytest.mark.parametrize('caso', ['ausente', 'falsa', 'vieja', 'futura', 'alterado', 'v1_doble',
    't_doble', 'sin_t', 'sin_v1', 'extra', 'cabecera_doble'])
def test_firma_antes_de_json_sin_guardar(cliente, caso):
    cuerpo = b'no es json'
    cabecera = firma(cuerpo)
    if caso == 'ausente':
        cabecera = None
    elif caso == 'falsa':
        cabecera = f't={int(time.time())},v1=' + '0' * 64
    elif caso in ('vieja', 'futura'):
        cabecera = firma(cuerpo, int(time.time()) + (-301 if caso == 'vieja' else 301))
    elif caso == 'alterado':
        cuerpo += b'!'
    elif caso == 'v1_doble':
        cabecera += ',v1=' + '0' * 64
    elif caso == 't_doble':
        cabecera += ',t=1'
    elif caso == 'sin_t':
        cabecera = cabecera.split(',')[1]
    elif caso == 'sin_v1':
        cabecera = cabecera.split(',')[0]
    elif caso == 'extra':
        cabecera += ',otra=1'
    headers = [] if cabecera is None else [('X-Gateway-Signature', cabecera)]
    if caso == 'cabecera_doble':
        headers *= 2
    res = cliente.post(RUTA, content=cuerpo, headers=headers)
    assert res.status_code == 401 and res.json()['code'] == 'FIRMA_INVALIDA'
    assert not cabecera or cabecera not in res.text
    psycopg.connect.assert_not_called()


def test_sin_secreto(cliente, monkeypatch):
    monkeypatch.delenv('SALVABOLSA_PASARELA_SECRETO')
    res = enviar(cliente, CUERPO)
    assert res.status_code == 500 and res.json()['code'] == 'ERROR_INTERNO'


def test_json_roto_con_firma_valida(cliente):
    cuerpo = b'{invalido'
    res = cliente.post(RUTA, content=cuerpo, headers={'X-Gateway-Signature': firma(cuerpo)})
    assert res.status_code == 400
    psycopg.connect.assert_not_called()


@pytest.mark.parametrize('datos', [None, {}, [], CUERPO | {'monto': True}, CUERPO | {'monto': 1.5},
    CUERPO | {'monto': '2990'}, CUERPO | {'monto': -1}, CUERPO | {'tipo': 'OTRO'},
    CUERPO | {'ocurridoEn': '2026-01-01'}, CUERPO | {'sesionPagoId': 2},
    CUERPO | {'tipo': 'REEMBOLSO_COMPLETADO'}])
def test_forma(cliente, datos):
    res = enviar(cliente, datos)
    assert res.status_code == 400 and res.json()['code'] == 'VALIDACION_ESQUEMA'
    psycopg.connect.assert_not_called()


@pytest.mark.parametrize('campo', ['eventId', 'sesionPagoId', 'numeroPedido',
    'transaccionId', 'reembolsoId', 'motivoRechazo', 'moneda', 'tipo'])
def test_caracter_nulo_con_firma_valida_sin_conectar(cliente, campo):
    datos = CUERPO | {campo: CUERPO.get(campo, 'referencia') + '\x00'}
    res = enviar(cliente, datos)
    assert res.status_code == 400 and res.json()['code'] == 'VALIDACION_ESQUEMA'
    psycopg.connect.assert_not_called()


@pytest.mark.parametrize('campo', ['eventId', 'sesionPagoId', 'numeroPedido',
    'transaccionId', 'reembolsoId', 'motivoRechazo'])
def test_pg_caracter_nulo_con_firma_valida_sin_cambios(pg, escenario, campo):
    _, datos, _ = escenario()
    tablas = ('eventos_pasarela', 'pagos', 'reembolsos', 'auditoria', 'pedidos')
    antes = {t: filas(pg, f'SELECT * FROM salvabolsa.{t} ORDER BY id') for t in tablas}
    res = enviar(pg['cliente'], datos | {campo: datos.get(campo, 'referencia') + '\x00'})
    assert res.status_code == 400 and res.json()['code'] == 'VALIDACION_ESQUEMA'
    for tabla in tablas:
        assert filas(pg, f'SELECT * FROM salvabolsa.{tabla} ORDER BY id') == antes[tabla]


def test_contrato():
    contrato = yaml.safe_load(Path('docs/openapi.yaml').read_text(encoding='utf-8'))
    for modelo in (eventos_pago.WebhookEventoPago, eventos_pago.WebhookAck):
        assert set(modelo.model_fields) == set(contrato['components']['schemas'][modelo.__name__]['properties'])
    assert app.openapi()['paths'][RUTA]['post']['operationId'] == 'recibirEventoPago'


def test_404(cliente, monkeypatch):
    conn = MagicMock()
    conn.__enter__.return_value = conn
    conn.execute.return_value.fetchone.return_value = None
    monkeypatch.setattr(psycopg, 'connect', lambda **kw: conn)
    assert enviar(cliente, CUERPO).status_code == 404
    assert all('INSERT' not in call.args[0] for call in conn.execute.call_args_list)


def test_exito_sin_login_y_fallo_envio_no_cambia_ack(cliente, monkeypatch):
    ack = dict(eventId=CUERPO['eventId'], resultado='PROCESADO', efecto='SIN_EFECTO',
               procesadoEn=AHORA.isoformat())
    monkeypatch.setattr(eventos_pago, 'procesar', lambda datos: ack)
    monkeypatch.setattr(reembolsos, 'enviar_pendientes', MagicMock(side_effect=RuntimeError('privado')))
    res = enviar(cliente, CUERPO)
    assert res.status_code == 200 and res.json() == ack


def test_error_inesperado_no_filtra(cliente, monkeypatch):
    monkeypatch.setattr(eventos_pago, 'procesar', MagicMock(side_effect=RuntimeError('privado')))
    res = enviar(cliente, CUERPO)
    assert res.status_code == 500 and 'privado' not in res.text


def test_lock_timeout_revierte_y_responde_error_interno(cliente, monkeypatch):
    conn = MagicMock()
    conn.__enter__.return_value = conn
    monkeypatch.setattr(psycopg, 'connect', lambda **kw: conn)
    monkeypatch.setattr(eventos_pago, 'bloquear',
                        MagicMock(side_effect=psycopg.errors.LockNotAvailable('privado')))
    enviar_reembolsos = MagicMock()
    monkeypatch.setattr(reembolsos, 'enviar_pendientes', enviar_reembolsos)
    res = enviar(cliente, CUERPO)
    assert res.status_code == 500 and res.json()['code'] == 'ERROR_INTERNO'
    assert 'privado' not in res.text
    assert conn.__exit__.call_args.args[0] is psycopg.errors.LockNotAvailable
    enviar_reembolsos.assert_not_called()
    assert all('INSERT' not in call.args[0] for call in conn.execute.call_args_list)


@pytest.fixture
def escenario(pg, claves, monkeypatch):
    monkeypatch.setenv('SALVABOLSA_PASARELA_SECRETO', SECRETO)
    monkeypatch.setenv('SALVABOLSA_PASARELA', 'simulador')
    def crear(cantidad=1, stock=5):
        pub = pg['publicar'](stock)
        res = agregar(pg, pub, cantidad)
        assert res.status_code == 201, res.text
        pedido = res.json()['pedidos'][0]
        sesion = pagar(pg, pedido['pedidoId'])
        assert sesion.status_code == 201, sesion.text
        datos = CUERPO | dict(eventId=str(uuid4()), sesionPagoId=sesion.json()['sesionPagoId'],
            numeroPedido=pedido['numeroPedido'], monto=sesion.json()['monto'], transaccionId=str(uuid4()))
        return pedido, datos, pub
    return crear


def comprobar_dinero(pg):
    for pago in filas(pg, 'SELECT * FROM salvabolsa.pagos'):
        movs = filas(pg, 'SELECT * FROM salvabolsa.movimientos_financieros WHERE pago_id=%s', (pago['id'],))
        entrada = sum(m['monto_clp'] for m in movs if m['origen'] == 'EXTERNO')
        salida = sum(m['monto_clp'] for m in movs if m['destino'] == 'REEMBOLSADO')
        custodia = sum((m['monto_clp'] if m['destino'] == 'EN_CUSTODIA' else 0) -
                       (m['monto_clp'] if m['origen'] == 'EN_CUSTODIA' else 0) for m in movs)
        assert entrada == (pago['monto_clp'] if pago['estado'] == 'APROBADO' else 0)
        assert entrada == salida + custodia and custodia >= 0


def liberar(pg, instante):
    with pg['conectar']() as conn:
        conn.execute('SELECT id FROM salvabolsa.vecinos WHERE id=%s FOR UPDATE', (pg['vecino'],))
        pedido = conn.execute('SELECT * FROM salvabolsa.pedidos ORDER BY id FOR UPDATE').fetchone()
        if pedido['estado'] == 'EN_CARRITO':
            estados.liberar_pedido(conn, pedido, instante, True)
            return True
    return False


@pytest.mark.parametrize('desenlace', ['rollback', 'reservada', 'timeout'])
def test_pg_tardio_espera_bolsa_bloqueada(pg, escenario, monkeypatch, desenlace):
    pedido, datos, pub = escenario(stock=1)
    instante = datetime.fromisoformat(pedido['retencionExpiraEn']) + timedelta(seconds=30)
    monkeypatch.setattr(reloj, 'ahora', lambda c: instante)
    assert liberar(pg, instante)
    assert filas(pg, 'SELECT estado FROM salvabolsa.pedidos') == [{'estado': 'ANULADO'}]
    bolsas = filas(pg, 'SELECT id,estado FROM salvabolsa.bolsas WHERE publicacion_id=%s', (pub,))
    assert len(bolsas) == 1 and bolsas[0]['estado'] == 'DISPONIBLE'
    tablas = ('eventos_pasarela', 'reembolsos', 'pagos', 'pedidos', 'reservas',
              'bolsas', 'auditoria', 'movimientos_financieros', 'operaciones_pasarela',
              'notificaciones', 'credenciales_retiro')
    antes = {t: filas(pg, f'SELECT * FROM salvabolsa.{t} ORDER BY id') for t in tablas}
    if desenlace == 'timeout':
        monkeypatch.setattr(eventos_pago, 'LOCK_TIMEOUT', '1s')
    nombre = 'r2_' + uuid4().hex
    monkeypatch.setattr(psycopg, 'connect',
                        lambda **kw: pg['conectar'](application_name=nombre, **kw))
    # Conexiones independientes: titular del lock, webhook en otro hilo y observador.
    with pg['conectar']() as titular, pg['conectar'](autocommit=True) as observador:
        titular.execute('SELECT id FROM salvabolsa.bolsas WHERE id=%s FOR UPDATE',
                        (bolsas[0]['id'],))
        with ThreadPoolExecutor(max_workers=1) as pool:
            futuro = pool.submit(enviar, TestClient(app), datos)
            try:
                limite = time.monotonic() + 3
                esperando = False
                pausa = Event()
                while time.monotonic() < limite:
                    esperando = observador.execute("""SELECT 1 FROM pg_stat_activity
                        WHERE application_name=%s AND wait_event_type='Lock'
                          AND %s=ANY(pg_blocking_pids(pid))""",
                        (nombre, titular.info.backend_pid)).fetchone() is not None
                    if esperando or futuro.done():
                        break
                    pausa.wait(0.01)
                assert esperando, 'El webhook debe esperar el lock de la bolsa disponible'
                if desenlace == 'reservada':
                    titular.execute("UPDATE salvabolsa.bolsas SET estado='RESERVADA' WHERE id=%s",
                                    (bolsas[0]['id'],))
                    estados.auditar(titular, 'bolsas', bolsas[0]['id'], 'DISPONIBLE', 'RESERVADA')
                    titular.commit()
                elif desenlace == 'rollback':
                    titular.rollback()
                res = futuro.result(timeout=7)
            finally:
                # Liberar incluso si falla la sincronizacion, antes de esperar al hilo.
                titular.rollback()
    if desenlace == 'timeout':
        assert res.status_code == 500 and res.json()['code'] == 'ERROR_INTERNO'
        for tabla in tablas:
            assert filas(pg, f'SELECT * FROM salvabolsa.{tabla} ORDER BY id') == antes[tabla]
        # El mismo evento se puede reintentar tras liberar el lock.
        res = enviar(pg['cliente'], datos)
        assert res.status_code == 200, res.text
        assert res.json()['resultado'] == 'PROCESADO'
        assert res.json()['efecto'] == 'PAGO_TARDIO_CONSOLIDADO'
    else:
        assert res.status_code == 200, res.text
        assert res.json()['efecto'] == ('PAGO_TARDIO_CONSOLIDADO' if desenlace == 'rollback'
                                       else 'PAGO_TARDIO_REEMBOLSO_TOTAL')
    reintegros = filas(pg, 'SELECT monto_clp FROM salvabolsa.reembolsos')
    assert reintegros == ([{'monto_clp': datos['monto']}] if desenlace == 'reservada' else [])
    assert len(filas(pg, 'SELECT id FROM salvabolsa.eventos_pasarela')) == 1
    comprobar_dinero(pg)


def test_pg_confirmado_duplicado_y_auditoria(pg, escenario):
    pedido, datos, _ = escenario()
    res = enviar(pg['cliente'], datos)
    assert res.status_code == 200, res.text
    assert res.json()['efecto'] == 'PEDIDO_CONFIRMADO'
    assert enviar(pg['cliente'], datos).json()['resultado'] == 'DUPLICADO_IGNORADO'
    assert enviar(pg['cliente'], datos | {'eventId': str(uuid4())}).json()['efecto'] == 'SIN_EFECTO'
    assert len(filas(pg, 'SELECT id FROM salvabolsa.credenciales_retiro')) == 1
    assert len(filas(pg, 'SELECT id FROM salvabolsa.notificaciones')) == 2
    evento = filas(pg, 'SELECT * FROM salvabolsa.eventos_pasarela')[0]
    assert set(evento['payload_minimizado']) == {'tipo', 'monto', 'sesionPagoId', 'numeroPedido'}
    assert filas(pg, "SELECT estado FROM salvabolsa.reservas") == [{'estado': 'ADJUDICADA'}]
    assert filas(pg, "SELECT actor_tipo FROM salvabolsa.auditoria WHERE entidad='credenciales_retiro'") == [
        {'actor_tipo': 'PASARELA'}]
    comprobar_dinero(pg)


def test_pg_diez_hilos(pg, escenario):
    _, datos, _ = escenario()
    barrera = Barrier(10)
    def ejecutar(_):
        barrera.wait(timeout=10)
        return enviar(TestClient(app), datos)
    with ThreadPoolExecutor(max_workers=10) as pool:
        resultados = list(pool.map(ejecutar, range(10)))
    assert all(r.status_code == 200 for r in resultados), [r.text for r in resultados]
    assert sum(r.json()['resultado'] == 'PROCESADO' for r in resultados) == 1
    assert len(filas(pg, 'SELECT id FROM salvabolsa.movimientos_financieros')) == 1
    assert len(filas(pg, 'SELECT id FROM salvabolsa.eventos_pasarela')) == 1


@pytest.mark.parametrize('segundos', [0, 30])
@pytest.mark.parametrize('liberado', [False, True])
@pytest.mark.parametrize('stock', [True, False])
def test_pg_tardio_y_retencion_exacta(pg, escenario, monkeypatch, segundos, liberado, stock):
    pedido, datos, _ = escenario(stock=1)
    instante = datetime.fromisoformat(pedido['retencionExpiraEn']) + timedelta(seconds=segundos)
    monkeypatch.setattr(reloj, 'ahora', lambda c: instante)
    if liberado or not stock:
        liberar(pg, instante)
    if not stock:
        filas(pg, "UPDATE salvabolsa.bolsas SET estado='EXPIRADA' RETURNING id")
    res = enviar(pg['cliente'], datos)
    assert res.status_code == 200, res.text
    assert res.json()['efecto'] == ('PAGO_TARDIO_CONSOLIDADO' if stock else 'PAGO_TARDIO_REEMBOLSO_TOTAL')
    assert len(filas(pg, 'SELECT id FROM salvabolsa.reembolsos')) == (0 if stock else 1)
    comprobar_dinero(pg)


def test_pg_tardio_sin_bolsas_notifica_vecino_una_vez_y_audita(pg, escenario, monkeypatch):
    pedido, datos, _ = escenario(stock=1)
    instante = datetime.fromisoformat(pedido['retencionExpiraEn']) + timedelta(seconds=30)
    monkeypatch.setattr(reloj, 'ahora', lambda c: instante)
    liberar(pg, instante)
    filas(pg, "UPDATE salvabolsa.bolsas SET estado='EXPIRADA' RETURNING id")
    pago = filas(pg, 'SELECT id FROM salvabolsa.pagos')[0]

    res = enviar(pg['cliente'], datos)
    assert res.status_code == 200, res.text
    assert res.json()['efecto'] == 'PAGO_TARDIO_REEMBOLSO_TOTAL'
    assert filas(pg, 'SELECT estado FROM salvabolsa.pedidos') == [{'estado': 'CANCELADO_REEMBOLSO'}]
    assert filas(pg, 'SELECT motivo,monto_clp FROM salvabolsa.reembolsos') == [
        {'motivo': 'PAGO_TARDIO', 'monto_clp': datos['monto']}]

    def comprobar_notificacion():
        notificaciones = filas(pg, 'SELECT * FROM salvabolsa.notificaciones')
        assert len(notificaciones) == 1
        fila = notificaciones[0]
        assert fila['usuario_id'] == pg['vecino']
        assert str(fila['pedido_id']) == pedido['pedidoId']
        assert fila['tipo'] == 'PAGO_TARDIO_REEMBOLSO_TOTAL'
        assert fila['deduplicacion'] == f"pago-tardio:{pago['id']}"
        assert fila['estado'] == 'PENDIENTE'
        assert fila['programada_at'] == instante
        assert filas(pg, """SELECT entidad_id,actor_tipo,antes,despues FROM salvabolsa.auditoria
            WHERE entidad='notificaciones'""") == [dict(entidad_id=str(fila['id']),
                actor_tipo='PASARELA', antes={'estado': None}, despues={'estado': 'PENDIENTE'})]

    comprobar_notificacion()
    repetido = enviar(pg['cliente'], datos)
    assert repetido.status_code == 200, repetido.text
    assert repetido.json()['resultado'] == 'DUPLICADO_IGNORADO'
    comprobar_notificacion()
    otro = enviar(pg['cliente'], datos | {'eventId': str(uuid4())})
    assert otro.status_code == 200, otro.text
    assert otro.json()['efecto'] == 'SIN_EFECTO'
    comprobar_notificacion()
    comprobar_dinero(pg)


def test_pg_limite_exacto(pg, escenario, monkeypatch):
    pedido, datos, _ = escenario()
    instante = datetime.fromisoformat(pedido['ventana']['limiteRetiro'])
    monkeypatch.setattr(reloj, 'ahora', lambda c: instante)
    res = enviar(pg['cliente'], datos)
    assert res.status_code == 200 and res.json()['efecto'] == 'PAGO_TARDIO_REEMBOLSO_TOTAL'
    assert filas(pg, "SELECT id FROM salvabolsa.reservas WHERE estado='ADJUDICADA'") == []


@pytest.mark.parametrize('otra', [True, False])
def test_pg_falta_una_de_tres_o_reemplazo(pg, escenario, monkeypatch, otra):
    pedido, datos, _ = escenario(cantidad=3, stock=4 if otra else 3)
    instante = AHORA + timedelta(minutes=10, seconds=30)
    liberar(pg, instante)
    filas(pg, """UPDATE salvabolsa.bolsas SET estado='EXPIRADA'
        WHERE id=(SELECT bolsa_id FROM salvabolsa.reservas ORDER BY bolsa_id LIMIT 1) RETURNING id""")
    monkeypatch.setattr(reloj, 'ahora', lambda c: instante)
    res = enviar(pg['cliente'], datos)
    assert res.status_code == 200, res.text
    assert res.json()['efecto'] == ('PAGO_TARDIO_CONSOLIDADO' if otra else 'PAGO_TARDIO_REEMBOLSO_TOTAL')
    adjudicadas = filas(pg, "SELECT id FROM salvabolsa.reservas WHERE estado='ADJUDICADA'")
    assert len(adjudicadas) == (3 if otra else 0)
    assert len(filas(pg, "SELECT id FROM salvabolsa.bolsas WHERE estado='DISPONIBLE'")) == (0 if otra else 2)
    comprobar_dinero(pg)


def test_pg_fin_publicacion_exacto(pg, escenario, monkeypatch):
    _, datos, _ = escenario()
    instante = AHORA + timedelta(hours=1)
    monkeypatch.setattr(reloj, 'ahora', lambda c: instante)
    res = enviar(pg['cliente'], datos)
    assert res.status_code == 200 and res.json()['efecto'] == 'PAGO_TARDIO_REEMBOLSO_TOTAL'


def test_pg_vaciar_y_pagar(pg, escenario):
    _, datos, _ = escenario()
    assert pg['cliente'].delete(BASE, headers=pg['headers']).status_code == 204
    res = enviar(pg['cliente'], datos)
    assert res.status_code == 200 and res.json()['efecto'] == 'PAGO_TARDIO_CONSOLIDADO'


@pytest.mark.parametrize('cambio,codigo', [({'monto': 123}, 422), ({'moneda': 'USD'}, 422),
    ({'numeroPedido': 'otro'}, 404), ({'sesionPagoId': 'otra'}, 404)])
def test_pg_rechazado_y_corregido(pg, escenario, cambio, codigo):
    _, datos, _ = escenario()
    assert enviar(pg['cliente'], datos | cambio).status_code == codigo
    assert filas(pg, 'SELECT id FROM salvabolsa.eventos_pasarela') == []
    assert enviar(pg['cliente'], datos).json()['efecto'] == 'PEDIDO_CONFIRMADO'


@pytest.mark.parametrize('primero', ['PAGO_RECHAZADO', 'SESION_VENCIDA'])
def test_pg_desorden(pg, escenario, primero):
    _, datos, _ = escenario()
    res = enviar(pg['cliente'], datos | {'tipo': primero})
    assert res.json()['efecto'] == ('PAGO_RECHAZADO_REINTENTO_PERMITIDO' if primero == 'PAGO_RECHAZADO'
                                   else 'SESION_VENCIDA_REGISTRADA')
    assert enviar(pg['cliente'], datos | {'eventId': str(uuid4())}).json()['efecto'] == 'PEDIDO_CONFIRMADO'
    for tipo in ('PAGO_RECHAZADO', 'SESION_VENCIDA'):
        assert enviar(pg['cliente'], datos | {'tipo': tipo, 'eventId': str(uuid4())}).json()['efecto'] == 'SIN_EFECTO'
    assert filas(pg, 'SELECT estado FROM salvabolsa.pagos') == [{'estado': 'APROBADO'}]
    comprobar_dinero(pg)


@pytest.mark.xfail(strict=False, reason=(
    'Problema conocido pendiente de decisión del equipo: una aprobación de la sesión original '
    'puede confirmar el pedido con un pago aplicado de monto distinto al total tras editar el carrito'))
@pytest.mark.parametrize('primero', ['PAGO_RECHAZADO', 'SESION_VENCIDA'])
@pytest.mark.parametrize('cantidad,total_final', [(1, 5980), (2, 2990)],
                         ids=['agregar-bolsa', 'quitar-bolsa'])
def test_pg_aprobacion_tras_editar_total_no_aplica_monto_distinto(pg, escenario, primero,
                                                               cantidad, total_final):
    pedido, datos, pub = escenario(cantidad=cantidad)
    assert pedido['total'] == datos['monto'] == cantidad * 2990
    res = enviar(pg['cliente'], datos | {'tipo': primero})
    assert res.status_code == 200, res.text

    if cantidad == 1:
        res = agregar(pg, pub)
        assert res.status_code == 201, res.text
    else:
        res = pg['cliente'].delete(BASE + '/items/' + pedido['items'][0]['itemId'],
                                   headers=pg['headers'])
        assert res.status_code == 200, res.text
    assert filas(pg, 'SELECT total_clp FROM salvabolsa.pedidos WHERE id=%s',
                 (pedido['pedidoId'],)) == [{'total_clp': total_final}]

    # La misma sesión y el mismo monto originales, con un evento nuevo de aprobación.
    enviar(pg['cliente'], datos | {'eventId': str(uuid4())})
    assert filas(pg, """SELECT p.id, p.total_clp, pago.monto_clp
        FROM salvabolsa.pedidos p JOIN salvabolsa.pagos pago ON pago.pedido_id=p.id
        WHERE p.id=%s AND p.estado='CONFIRMADO' AND pago.aplicado
          AND pago.monto_clp<>p.total_clp""", (pedido['pedidoId'],)) == []


def test_pg_rechazo_vencido(pg, escenario, monkeypatch):
    _, datos, _ = escenario()
    monkeypatch.setattr(reloj, 'ahora', lambda c: AHORA + timedelta(minutes=10))
    assert enviar(pg['cliente'], datos | {'tipo': 'PAGO_RECHAZADO'}).json()['efecto'] == 'SIN_EFECTO'


def test_pg_cobro_doble(pg, escenario):
    pedido, datos, _ = escenario()
    assert enviar(pg['cliente'], datos | {'tipo': 'PAGO_RECHAZADO'}).status_code == 200
    nueva = pagar(pg, pedido['pedidoId'])
    assert nueva.status_code == 201, nueva.text
    assert enviar(pg['cliente'], datos | {'eventId': str(uuid4())}).json()['efecto'] == 'PEDIDO_CONFIRMADO'
    segundo = datos | dict(eventId=str(uuid4()), transaccionId=str(uuid4()), sesionPagoId=nueva.json()['sesionPagoId'])
    assert enviar(pg['cliente'], segundo).json()['efecto'] == 'SIN_EFECTO'
    assert filas(pg, 'SELECT motivo,monto_clp FROM salvabolsa.reembolsos') == [
        {'motivo': 'COBRO_DUPLICADO', 'monto_clp': datos['monto']}]
    assert len(filas(pg, 'SELECT id FROM salvabolsa.pagos WHERE aplicado')) == 1
    assert len(filas(pg, "SELECT id FROM salvabolsa.pagos WHERE estado='APROBADO'")) == 2
    assert filas(pg, 'SELECT estado FROM salvabolsa.pedidos') == [{'estado': 'CONFIRMADO'}]
    comprobar_dinero(pg)


@pytest.mark.parametrize('fallo', ['credencial', 'auditoria'])
def test_pg_rollback(pg, escenario, monkeypatch, fallo):
    _, datos, _ = escenario()
    antes = filas(pg, 'SELECT count(*) AS n FROM salvabolsa.auditoria')
    modulo, funcion = (credenciales, 'emitir') if fallo == 'credencial' else (auditoria, 'registrar')
    with monkeypatch.context() as m:
        m.setattr(modulo, funcion, MagicMock(side_effect=RuntimeError('dato privado')))
        res = enviar(pg['cliente'], datos)
        assert res.status_code == 500 and 'dato privado' not in res.text
    assert filas(pg, 'SELECT estado FROM salvabolsa.pedidos') == [{'estado': 'EN_CARRITO'}]
    assert filas(pg, 'SELECT id FROM salvabolsa.eventos_pasarela') == []
    assert filas(pg, 'SELECT id FROM salvabolsa.movimientos_financieros') == []
    assert filas(pg, 'SELECT count(*) AS n FROM salvabolsa.auditoria') == antes
    assert enviar(pg['cliente'], datos).json()['efecto'] == 'PEDIDO_CONFIRMADO'


def test_pg_aprobar_y_liberar_concurrentes(pg, escenario):
    _, datos, _ = escenario()
    barrera = Barrier(2)
    def aprobar():
        barrera.wait(timeout=10)
        return enviar(TestClient(app), datos)
    def soltar():
        barrera.wait(timeout=10)
        return liberar(pg, AHORA)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(aprobar), pool.submit(soltar)
        res, liberado = a.result(), b.result()
    assert res.status_code == 200, res.text
    assert res.json()['efecto'] == ('PAGO_TARDIO_CONSOLIDADO' if liberado else 'PEDIDO_CONFIRMADO')
    # La reserva original solo puede haber sido adjudicada o vencida, nunca ambas.
    reservas = filas(pg, 'SELECT estado FROM salvabolsa.reservas')
    assert sum(r['estado'] == 'ADJUDICADA' for r in reservas) == 1
    assert sum(r['estado'] == 'VENCIDA' for r in reservas) == int(liberado)
    comprobar_dinero(pg)
