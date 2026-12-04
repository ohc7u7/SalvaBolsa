from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import psycopg
import pytest
import yaml
from fastapi.testclient import TestClient

from app.main import app
from app.controladores import internas as rutas_internas
from app.servicios import estados, eventos_pago, reloj, vencimientos
from test_carrito import AHORA, agregar, filas, pg
from test_credenciales import claves
from test_eventos_pago import escenario

RUTAS = [('retenciones/liberar', 'liberar_retenciones', 'ejecutarLiberacionRetenciones'),
         ('bolsas/expirar', 'expirar_bolsas', 'ejecutarExpiracionBolsas')]
BASE = '/api/v1/internal/procesos/'


@pytest.fixture
def cliente(monkeypatch):
    monkeypatch.setenv('SALVABOLSA_SCHEDULER_KEY', 'servicio-prueba')
    monkeypatch.setattr(psycopg, 'connect', MagicMock(side_effect=AssertionError('No conectar')))
    return TestClient(app)


@pytest.mark.parametrize('ruta,servicio,operacion', RUTAS)
def test_autenticacion(cliente, firmar, ruta, servicio, operacion):
    for headers in ({}, {'X-Scheduler-Key': 'incorrecta'}, firmar(uuid4(), rol='VECINO'),
                    firmar(uuid4(), uuid4()), [('X-Scheduler-Key', 'servicio-prueba')]*2):
        respuesta = cliente.post(BASE + ruta, headers=headers)
        assert respuesta.status_code == 401
        assert respuesta.json()['code'] == 'NO_AUTENTICADO'
    psycopg.connect.assert_not_called()


@pytest.mark.parametrize('ruta,servicio,operacion', RUTAS)
def test_sin_configurar(cliente, monkeypatch, ruta, servicio, operacion):
    monkeypatch.delenv('SALVABOLSA_SCHEDULER_KEY')
    respuesta = cliente.post(BASE + ruta)
    assert respuesta.status_code == 500 and respuesta.json()['code'] == 'ERROR_INTERNO'
    psycopg.connect.assert_not_called()


@pytest.mark.parametrize('ruta,servicio,operacion', RUTAS)
def test_exito_contrato_y_error(cliente, monkeypatch, ruta, servicio, operacion):
    resultado = dict(ejecutadoEn=AHORA, pedidosAnulados=[], bolsasLiberadasDisponibles=0,
                    bolsasLiberadasExpiradas=0, omitidosPorPagoConfirmado=0) if servicio == 'liberar_retenciones' else dict(
                        ejecutadoEn=AHORA, publicacionesProcesadas=0, bolsasExpiradas=0)
    monkeypatch.setattr(vencimientos, servicio, lambda: resultado)
    headers = {'X-Scheduler-Key': 'servicio-prueba'}
    respuesta = cliente.post(BASE + ruta, headers=headers)
    assert respuesta.status_code == 200
    assert respuesta.json() == resultado | {'ejecutadoEn': AHORA.isoformat()}
    contrato = yaml.safe_load(Path('docs/openapi.yaml').read_text(encoding='utf-8'))
    esquema = contrato['paths']['/internal/procesos/' + ruta]['post']['responses']['200']['content']['application/json']['schema']['$ref'].split('/')[-1]
    assert set(resultado) == set(contrato['components']['schemas'][esquema]['properties'])
    assert set(getattr(rutas_internas, esquema).model_fields) == set(resultado)
    operacion_api = app.openapi()['paths'][BASE + ruta]['post']
    assert operacion_api['operationId'] == operacion
    assert operacion_api['security'] == [{'schedulerKey': []}]
    monkeypatch.setattr(vencimientos, servicio, MagicMock(side_effect=RuntimeError('dato privado')))
    respuesta = cliente.post(BASE + ruta, headers=headers)
    assert respuesta.status_code == 500 and 'dato privado' not in respuesta.text


def simultaneas(*acciones):
    barrera = Barrier(len(acciones))
    def ejecutar(accion):
        barrera.wait(timeout=10)
        return accion()
    with ThreadPoolExecutor(max_workers=len(acciones)) as pool:
        futuros = [pool.submit(ejecutar, accion) for accion in acciones]
        return [f.result(timeout=30) for f in futuros]


def crear_pedido(pg, **kwargs):
    publicacion = pg['publicar'](**kwargs)
    respuesta = agregar(pg, publicacion)
    assert respuesta.status_code == 201, respuesta.text
    return UUID(respuesta.json()['pedidos'][0]['pedidoId']), publicacion


@pytest.mark.parametrize('segundos,expiradas', [(599, None), (600, 0), (3600, 1)])
def test_limites_retencion_y_repeticion(pg, monkeypatch, segundos, expiradas):
    pedido, _ = crear_pedido(pg, cantidad=1)
    monkeypatch.setattr(reloj, 'ahora', lambda c: AHORA + timedelta(seconds=segundos))
    resultado = vencimientos.liberar_retenciones()
    assert resultado['pedidosAnulados'] == ([] if expiradas is None else [pedido])
    assert resultado['bolsasLiberadasExpiradas'] == (expiradas or 0)
    assert resultado['bolsasLiberadasDisponibles'] == int(expiradas == 0)
    assert vencimientos.liberar_retenciones()['pedidosAnulados'] == []
    estado = 'RESERVADA' if expiradas is None else ('EXPIRADA' if expiradas else 'DISPONIBLE')
    assert filas(pg, 'SELECT estado FROM salvabolsa.bolsas') == [{'estado': estado}]


def test_fin_exacto_lotes_reservada_y_repeticion(pg, monkeypatch):
    crear_pedido(pg, cantidad=105)
    monkeypatch.setattr(reloj, 'ahora', lambda c: AHORA + timedelta(seconds=3599))
    assert vencimientos.expirar_bolsas(limite=7)['bolsasExpiradas'] == 0
    monkeypatch.setattr(reloj, 'ahora', lambda c: AHORA + timedelta(hours=1))
    resultado = vencimientos.expirar_bolsas(limite=7)
    assert resultado['bolsasExpiradas'] == 104 and resultado['publicacionesProcesadas'] == 1
    assert filas(pg, "SELECT estado FROM salvabolsa.bolsas WHERE estado='RESERVADA'") == [{'estado': 'RESERVADA'}]
    assert vencimientos.liberar_retenciones()['bolsasLiberadasExpiradas'] == 1
    assert vencimientos.expirar_bolsas()['bolsasExpiradas'] == 0
    assert len(filas(pg, "SELECT id FROM salvabolsa.auditoria WHERE entidad='bolsas' AND despues->>'estado'='EXPIRADA'")) == 105


def test_dos_ejecuciones(pg, monkeypatch):
    crear_pedido(pg, cantidad=105)
    monkeypatch.setattr(reloj, 'ahora', lambda c: AHORA + timedelta(hours=1))
    resultados = simultaneas(vencimientos.liberar_retenciones, vencimientos.liberar_retenciones)
    assert sum(len(r['pedidosAnulados']) for r in resultados) == 1
    resultados = simultaneas(vencimientos.expirar_bolsas, vencimientos.expirar_bolsas)
    assert sum(r['bolsasExpiradas'] for r in resultados) == 104
    assert len(filas(pg, "SELECT id FROM salvabolsa.auditoria WHERE entidad='bolsas' AND despues->>'estado'='EXPIRADA'")) == 105


def test_error_pedido_no_frena_lotes_y_revierte(pg, monkeypatch, firmar, caplog):
    pub = pg['publicar'](5)
    for _ in range(5):
        assert agregar(pg, pub, headers=firmar(pg['nuevo_vecino'](), rol='VECINO')).status_code == 201
    pedidos = filas(pg, 'SELECT id FROM salvabolsa.pedidos ORDER BY id')
    fallido = pedidos[0]['id']
    original = estados.liberar_pedido
    def liberar(conn, pedido, instante, vencido):
        resultado = original(conn, pedido, instante, vencido)
        if pedido['id'] == fallido:
            raise RuntimeError('dato privado')
        return resultado
    monkeypatch.setattr(estados, 'liberar_pedido', liberar)
    monkeypatch.setattr(reloj, 'ahora', lambda c: AHORA + timedelta(minutes=10))
    resultado = vencimientos.liberar_retenciones(limite=2)
    assert len(resultado['pedidosAnulados']) == 4
    assert [r.message for r in caplog.records] == [str(fallido)]
    assert filas(pg, 'SELECT estado FROM salvabolsa.pedidos WHERE id=%s', (fallido,)) == [{'estado': 'EN_CARRITO'}]
    assert filas(pg, "SELECT id FROM salvabolsa.auditoria WHERE entidad='pedidos' AND entidad_id=%s AND despues->>'estado'='ANULADO'", (str(fallido),)) == []


@pytest.mark.parametrize('repeticion', range(20))
def test_pago_aprobado_contra_liberacion(pg, escenario, monkeypatch, repeticion):
    pedido, datos, _ = escenario(stock=1)
    monkeypatch.setattr(reloj, 'ahora', lambda c: AHORA + timedelta(minutes=10))
    evento = eventos_pago.WebhookEventoPago.model_validate_json(__import__('json').dumps(datos))
    liberacion, pago = simultaneas(vencimientos.liberar_retenciones, lambda: eventos_pago.procesar(evento))
    # La retención vence una sola vez: gana SISTEMA o PASARELA. El pago tardío
    # puede consolidar de nuevo, según la regla ya implementada en T10.
    auditorias = filas(pg, """SELECT actor_tipo FROM salvabolsa.auditoria WHERE entidad='pedidos'
        AND entidad_id=%s AND antes->>'estado'='EN_CARRITO' AND despues->>'estado'='ANULADO'""", (pedido['pedidoId'],))
    assert len(auditorias) == 1
    assert bool(liberacion['pedidosAnulados']) == (auditorias[0]['actor_tipo'] == 'SISTEMA')
    assert filas(pg, 'SELECT estado FROM salvabolsa.pedidos WHERE id=%s', (pedido['pedidoId'],)) == [{'estado': 'CONFIRMADO'}]
    assert len(filas(pg, "SELECT id FROM salvabolsa.reservas WHERE estado='ADJUDICADA'")) == 1


def test_pago_confirmado_entre_seleccion_y_bloqueo(monkeypatch):
    conn = MagicMock()
    conn.__enter__.return_value = conn
    pedido = dict(id=uuid4(), vecino_id=uuid4(), estado='CONFIRMADO')
    lotes = iter([[pedido], []])
    def consultar(sql, params=None):
        respuesta = MagicMock()
        if 'ORDER BY id LIMIT' in sql:
            respuesta.fetchall.return_value = next(lotes)
        elif 'FROM salvabolsa.pedidos' in sql:
            respuesta.fetchone.return_value = pedido
        else:
            respuesta.fetchone.return_value = {'id': uuid4()}
        return respuesta
    conn.execute.side_effect = consultar
    monkeypatch.setattr(psycopg, 'connect', lambda **kw: conn)
    monkeypatch.setattr(reloj, 'ahora', lambda c: AHORA)
    resultado = vencimientos.liberar_retenciones()
    assert resultado['omitidosPorPagoConfirmado'] == 1 and resultado['pedidosAnulados'] == []
    assert not any('UPDATE' in c.args[0] and 'SELECT' not in c.args[0] for c in conn.execute.call_args_list)
