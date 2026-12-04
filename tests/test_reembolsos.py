from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.integraciones import pasarela
from app.servicios import movimientos, reembolsos, reloj
from test_carrito import AHORA, filas, pg
from test_credenciales import claves
from test_eventos_pago import escenario, enviar, comprobar_dinero


def test_simulador_determinista(monkeypatch):
    monkeypatch.setenv('SALVABOLSA_PASARELA', 'simulador')
    clave, pago = uuid4(), uuid4()
    a = pasarela.reembolsar(pago_id=pago, idempotencia=clave, monto=2990)
    assert a == pasarela.reembolsar(pago_id=pago, idempotencia=clave, monto=2990)
    assert a != pasarela.reembolsar(pago_id=pago, idempotencia=uuid4(), monto=2990)
    monkeypatch.delenv('SALVABOLSA_PASARELA')
    with pytest.raises(pasarela.ErrorPasarela):
        pasarela.reembolsar(pago_id=pago, idempotencia=clave, monto=2990)


@pytest.mark.parametrize('monto', [True, 1.5, '100', 0, -1, 3000])
def test_crear_valida_dinero(monto):
    conn = MagicMock()
    with pytest.raises(ValueError):
        reembolsos.crear(conn, {'monto_clp': 2990}, monto, 'PAGO_TARDIO')
    conn.execute.assert_not_called()


@pytest.mark.parametrize('monto', [True, 1.5, '100', 0, -1])
def test_movimiento_valida_dinero(monto):
    conn = MagicMock()
    with pytest.raises(ValueError):
        movimientos.registrar(conn, hecho='prueba', comercio_id=uuid4(), monto=monto,
                              origen='EXTERNO', destino='EN_CUSTODIA')
    conn.execute.assert_not_called()


@pytest.fixture
def pendiente(pg, escenario, monkeypatch):
    _, datos, _ = escenario()
    instante = AHORA + timedelta(hours=2)
    monkeypatch.setattr(reloj, 'ahora', lambda c: instante)
    # Simular caída del trabajador tras el commit del evento.
    with monkeypatch.context() as m:
        m.setattr(reembolsos, 'enviar_pendientes', MagicMock(side_effect=RuntimeError()))
        res = enviar(pg['cliente'], datos)
        assert res.status_code == 200 and res.json()['efecto'] == 'PAGO_TARDIO_REEMBOLSO_TOTAL'
    return datos, instante


def evento_reembolso(pg, datos, tipo):
    operacion, = filas(pg, "SELECT * FROM salvabolsa.operaciones_pasarela WHERE tipo='REEMBOLSO'")
    return datos | dict(eventId=str(uuid4()), tipo=tipo, reembolsoId=operacion['referencia_externa'])


def test_pg_creacion_y_envio_en_fases(pg, pendiente, monkeypatch):
    datos, instante = pendiente
    reembolso, = filas(pg, 'SELECT * FROM salvabolsa.reembolsos')
    operacion, = filas(pg, "SELECT * FROM salvabolsa.operaciones_pasarela WHERE tipo='REEMBOLSO'")
    assert reembolso['estado'] == 'PENDIENTE' and operacion['estado'] == 'PENDIENTE'
    assert operacion['proximo_intento_at'] == instante
    assert operacion['reintentar_hasta'] == instante + timedelta(hours=24)
    with pg['conectar']() as conn:
        pago = conn.execute('SELECT * FROM salvabolsa.pagos').fetchone()
        assert reembolsos.crear(conn, pago, pago['monto_clp'], 'PAGO_TARDIO')['id'] == reembolso['id']
    original = pasarela.reembolsar
    def comprobar(**kwargs):
        # Otra conexión puede tomar los locks: la llamada externa no conserva la transacción.
        with pg['conectar']() as conn:
            conn.execute('SELECT id FROM salvabolsa.vecinos FOR UPDATE NOWAIT')
            conn.execute('SELECT id FROM salvabolsa.pedidos FOR UPDATE NOWAIT')
            conn.execute('SELECT id FROM salvabolsa.reembolsos FOR UPDATE NOWAIT')
            conn.execute('SELECT id FROM salvabolsa.operaciones_pasarela FOR UPDATE NOWAIT')
        return original(**kwargs)
    monkeypatch.setattr(pasarela, 'reembolsar', comprobar)
    assert reembolsos.enviar_pendientes(10) == 1
    assert reembolsos.enviar_pendientes(10) == 0
    assert filas(pg, 'SELECT estado FROM salvabolsa.reembolsos') == [{'estado': 'ENVIADO'}]
    res = enviar(pg['cliente'], evento_reembolso(pg, datos, 'REEMBOLSO_COMPLETADO'))
    assert res.status_code == 200 and res.json()['efecto'] == 'REEMBOLSO_CONFIRMADO'
    assert filas(pg, 'SELECT estado FROM salvabolsa.reembolsos') == [{'estado': 'CONFIRMADO'}]
    assert filas(pg, "SELECT estado FROM salvabolsa.operaciones_pasarela WHERE tipo='REEMBOLSO'") == [
        {'estado': 'CONFIRMADA'}]
    assert filas(pg, 'SELECT estado FROM salvabolsa.pedidos') == [{'estado': 'CANCELADO_REEMBOLSO'}]
    comprobar_dinero(pg)


def test_pg_monto_reembolso_y_reenvio(pg, pendiente):
    datos, _ = pendiente
    # La cantidad del webhook se compara con el reembolso, no con el pago.
    filas(pg, 'UPDATE salvabolsa.reembolsos SET monto_clp=897 RETURNING id')
    reembolsos.enviar_pendientes(1)
    evento = evento_reembolso(pg, datos, 'REEMBOLSO_COMPLETADO')
    assert enviar(pg['cliente'], evento).status_code == 422
    assert enviar(pg['cliente'], evento | {'monto': 897}).json()['efecto'] == 'REEMBOLSO_CONFIRMADO'
    comprobar_dinero(pg)


@pytest.mark.parametrize('agotado', [False, True])
def test_pg_fallido_y_completado_desorden(pg, pendiente, monkeypatch, agotado):
    datos, instante = pendiente
    reembolsos.enviar_pendientes(1)
    if agotado:
        instante += timedelta(hours=24)
        monkeypatch.setattr(reloj, 'ahora', lambda c: instante)
    evento = evento_reembolso(pg, datos, 'REEMBOLSO_FALLIDO')
    res = enviar(pg['cliente'], evento)
    assert res.status_code == 200, res.text
    assert res.json()['efecto'] == ('SIN_EFECTO' if agotado else 'REEMBOLSO_REINTENTO_PROGRAMADO')
    assert filas(pg, 'SELECT estado FROM salvabolsa.reembolsos') == [
        {'estado': 'FALLIDO' if agotado else 'REINTENTANDO'}]
    op, = filas(pg, "SELECT * FROM salvabolsa.operaciones_pasarela WHERE tipo='REEMBOLSO'")
    assert op['proximo_intento_at'] == (None if agotado else instante + timedelta(minutes=15))
    evento = evento_reembolso(pg, datos, 'REEMBOLSO_COMPLETADO')
    assert enviar(pg['cliente'], evento).json()['efecto'] == 'REEMBOLSO_CONFIRMADO'
    assert enviar(pg['cliente'], evento).json()['resultado'] == 'DUPLICADO_IGNORADO'
    assert enviar(pg['cliente'], evento_reembolso(pg, datos, 'REEMBOLSO_FALLIDO')).json()['efecto'] == 'SIN_EFECTO'
    assert filas(pg, 'SELECT estado FROM salvabolsa.reembolsos') == [{'estado': 'CONFIRMADO'}]
    assert len(filas(pg, "SELECT id FROM salvabolsa.movimientos_financieros WHERE destino='REEMBOLSADO'")) == 1
    comprobar_dinero(pg)


def test_pg_error_envio_reintento_y_agotamiento(pg, pendiente, monkeypatch):
    _, instante = pendiente
    llamada = MagicMock(side_effect=pasarela.ErrorPasarela('dato privado'))
    monkeypatch.setattr(pasarela, 'reembolsar', llamada)
    assert reembolsos.enviar_pendientes(1) == 1
    assert filas(pg, 'SELECT estado FROM salvabolsa.reembolsos') == [{'estado': 'REINTENTANDO'}]
    assert 'dato privado' not in str(filas(pg, 'SELECT * FROM salvabolsa.intentos_pasarela'))
    monkeypatch.setattr(reloj, 'ahora', lambda c: instante + timedelta(minutes=15))
    assert reembolsos.enviar_pendientes(1) == 1
    monkeypatch.setattr(reloj, 'ahora', lambda c: instante + timedelta(hours=24))
    assert reembolsos.enviar_pendientes(1) == 0
    assert llamada.call_count == 2
    assert filas(pg, 'SELECT estado FROM salvabolsa.reembolsos') == [{'estado': 'FALLIDO'}]


def test_pg_dos_trabajadores(pg, pendiente, monkeypatch):
    barrera = Barrier(2)
    llamada = MagicMock(wraps=pasarela.reembolsar)
    monkeypatch.setattr(pasarela, 'reembolsar', llamada)
    def ejecutar():
        barrera.wait(timeout=10)
        return reembolsos.enviar_pendientes(1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(ejecutar), pool.submit(ejecutar)
        assert a.result() + b.result() == 1
    assert llamada.call_count == 1


def test_pg_reembolso_desconocido(pg, pendiente):
    datos, _ = pendiente
    reembolsos.enviar_pendientes(1)
    evento = evento_reembolso(pg, datos, 'REEMBOLSO_COMPLETADO')
    assert enviar(pg['cliente'], evento | {'reembolsoId': 'desconocido'}).status_code == 404
    assert enviar(pg['cliente'], evento).status_code == 200


@pytest.mark.parametrize('tipo,estado', [('REEMBOLSO_COMPLETADO', 'CONFIRMADO'),
                                      ('REEMBOLSO_FALLIDO', 'REINTENTANDO')])
def test_pg_evento_durante_envio_prevalece(pg, pendiente, monkeypatch, tipo, estado):
    datos, instante = pendiente
    reembolsos.enviar_pendientes(1)
    monkeypatch.setattr(reloj, 'ahora', lambda c: instante + timedelta(minutes=15))
    original = pasarela.reembolsar
    def responder(**kwargs):
        res = enviar(pg['cliente'], evento_reembolso(pg, datos, tipo))
        assert res.status_code == 200, res.text
        return original(**kwargs)
    monkeypatch.setattr(pasarela, 'reembolsar', responder)
    assert reembolsos.enviar_pendientes(1) == 1
    assert filas(pg, 'SELECT estado FROM salvabolsa.reembolsos') == [{'estado': estado}]
    comprobar_dinero(pg)


def test_pg_movimientos_idempotentes_y_saldo(pg, pendiente):
    with pg['conectar']() as conn:
        pedido = conn.execute('SELECT * FROM salvabolsa.pedidos').fetchone()
        pago = conn.execute('SELECT * FROM salvabolsa.pagos').fetchone()
        assert movimientos.saldo_disponible(conn, pedido['comercio_id']) == 0
        kwargs = dict(hecho=f"prueba:{pago['id']}", comercio_id=pedido['comercio_id'], pago_id=pago['id'],
                      monto=100, origen='EN_CUSTODIA', destino='DISPONIBLE')
        assert movimientos.registrar(conn, **kwargs)
        assert movimientos.registrar(conn, **kwargs) is None
        assert movimientos.saldo_disponible(conn, pedido['comercio_id']) == 100
        movimientos.registrar(conn, **(kwargs | dict(hecho='retiro-prueba', monto=30,
            origen='DISPONIBLE', destino='EN_TRANSFERENCIA')))
        assert movimientos.saldo_disponible(conn, pedido['comercio_id']) == 70
