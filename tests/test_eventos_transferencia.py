import hashlib
import hmac
import json
import time
from datetime import timedelta
from unittest.mock import MagicMock
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.integraciones import pasarela
from app.main import app
from app.nucleo.errores import ErrorAPI
from app.servicios import eventos_transferencia, retiros_fondos
from test_carrito import AHORA, filas, pg  # noqa: F401
from test_contrato_rutas import validar_respuesta
from test_retiros_fondos import clave_cuenta, fondos, saldo, solicitar, transferencia  # noqa: F401

SECRETO = 'secreto-exclusivo-de-prueba'

EVENTO = dict(eventId='evt_01', tipo='TRANSFERENCIA_COMPLETADA', ocurridoEn='2026-10-09T21:12:30-03:00',
              transferenciaId='tr_9a8b', referencia=str(uuid4()), monto=5433, moneda='CLP')


def cuerpo(**cambios):
    return json.dumps(EVENTO | cambios).encode()


def test_lee_evento_valido():
    datos = eventos_transferencia.leer(cuerpo(motivoFallo='CUENTA_DESTINO_INVALIDA', otro='se ignora'))
    assert (datos.tipo, str(datos.referencia), datos.monto) == ('TRANSFERENCIA_COMPLETADA', EVENTO['referencia'], 5433)
    assert datos.motivoFallo == 'CUENTA_DESTINO_INVALIDA'


@pytest.mark.parametrize('contenido', [
    b'{', b'[]', cuerpo(tipo='PAGO_APROBADO'), cuerpo(referencia='no-uuid'), cuerpo(moneda='USD'),
    cuerpo(monto=0), cuerpo(monto='5433'), cuerpo(ocurridoEn='2026-10-09T21:12:30'),
    cuerpo(eventId='a\x00b'), cuerpo(transferenciaId='x' * 151), cuerpo(motivoFallo='\x00'),
    json.dumps({k: v for k, v in EVENTO.items() if k != 'eventId'}).encode(),
])
def test_forma_invalida(contenido):
    with pytest.raises(ErrorAPI) as exc:
        eventos_transferencia.leer(contenido)
    assert (exc.value.estado, exc.value.codigo) == (400, 'VALIDACION_ESQUEMA')


RUTA = '/api/v1/webhooks/pasarela/transferencias'
PATH = '/webhooks/pasarela/transferencias'


def firma(contenido, t=None):
    t = str(int(time.time()) if t is None else t)
    return f"t={t},v1={hmac.new(SECRETO.encode(), t.encode() + b'.' + contenido, hashlib.sha256).hexdigest()}"


def enviar(cliente, contenido, cabecera=None):
    return cliente.post(RUTA, content=contenido,
                        headers={'X-Gateway-Signature': firma(contenido) if cabecera is None else cabecera})


@pytest.mark.parametrize('cabecera', ['', 't=1,v1=' + '0' * 64, 'v1=abc'])
def test_firma_invalida(monkeypatch, cabecera):
    monkeypatch.setenv('SALVABOLSA_PASARELA_SECRETO', SECRETO)
    monkeypatch.setattr(psycopg, 'connect', MagicMock(side_effect=AssertionError('No debe conectar')))
    res = enviar(TestClient(app), cuerpo(), cabecera)
    assert (res.status_code, res.json()['code']) == (401, 'FIRMA_INVALIDA')


@pytest.fixture
def evento(fondos, monkeypatch):
    monkeypatch.setenv('SALVABOLSA_PASARELA_SECRETO', SECRETO)
    assert solicitar(fondos).status_code == 201
    retiro = transferencia(fondos)
    def mandar(**cambios):
        datos = EVENTO | dict(eventId='evt_' + uuid4().hex, referencia=str(retiro['id']),
                              monto=retiro['monto_clp']) | cambios
        return enviar(fondos['pg']['cliente'], json.dumps(datos).encode())
    return dict(fondos, retiro=retiro, mandar=mandar)


def operacion(e):
    return filas(e['pg'], 'SELECT * FROM salvabolsa.operaciones_pasarela WHERE transferencia_id=%s',
                 (e['retiro']['id'],))[0]


def test_pg_completada_confirma_el_retiro(evento):
    e = evento
    res = e['mandar'](transferenciaId='tr_ok')
    validar_respuesta(res, 'post', PATH)
    assert res.json() | {'procesadoEn': None} == dict(eventId=res.json()['eventId'], resultado='PROCESADO',
                                                    estadoRetiro='TRANSFERIDO', procesadoEn=None)
    assert transferencia(e)['estado'] == 'TRANSFERIDO' and saldo(e) == 0
    assert operacion(e)['estado'] == 'CONFIRMADA' and operacion(e)['referencia_externa'] == 'tr_ok'
    evento_guardado, = filas(e['pg'], 'SELECT * FROM salvabolsa.eventos_pasarela')
    assert evento_guardado['estado'] == 'PROCESADO' and evento_guardado['firma_verificada']
    assert filas(e['pg'], 'SELECT * FROM salvabolsa.notificaciones WHERE transferencia_id=%s', (e['retiro']['id'],))


FALLIDA = dict(tipo='TRANSFERENCIA_FALLIDA', motivoFallo='CUENTA_DESTINO_INVALIDA')


def test_pg_fallida_programa_reintento(evento, monkeypatch):
    e = evento
    res = e['mandar'](**FALLIDA)
    validar_respuesta(res, 'post', PATH)
    assert (res.json()['resultado'], res.json()['estadoRetiro']) == ('PROCESADO', 'EN_TRANSFERENCIA')
    op = operacion(e)
    assert op['estado'] == 'REINTENTANDO' and op['proximo_intento_at'] == AHORA + timedelta(minutes=15)
    assert transferencia(e)['estado'] == 'EN_TRANSFERENCIA' and saldo(e) == 0
    # El planificador reenvía la orden cuando vence el plazo del reintento.
    e['tiempo'][0] = AHORA + timedelta(minutes=15)
    enviadas = []
    monkeypatch.setattr(pasarela, 'transferir', lambda **kw: enviadas.append(kw) or 'tr_reintento')
    assert retiros_fondos.enviar_pendientes() == 1 and len(enviadas) == 1


def test_pg_fallida_tras_24_horas_devuelve_el_saldo(evento):
    e = evento
    e['tiempo'][0] = AHORA + timedelta(hours=24)
    res = e['mandar'](**FALLIDA)
    assert res.json()['estadoRetiro'] == 'FALLIDO_REVERTIDO'
    assert operacion(e)['estado'] == 'FALLIDA' and saldo(e) == e['retiro']['monto_clp']


def test_pg_fallida_tras_completada_no_tiene_efecto(evento):
    e = evento
    assert e['mandar']().json()['estadoRetiro'] == 'TRANSFERIDO'
    res = e['mandar'](**FALLIDA)
    assert (res.json()['resultado'], res.json()['estadoRetiro']) == ('PROCESADO', 'TRANSFERIDO')
    assert operacion(e)['estado'] == 'CONFIRMADA' and saldo(e) == 0


def movimientos_resueltos(e):
    return filas(e['pg'], "SELECT * FROM salvabolsa.movimientos_financieros WHERE origen='EN_TRANSFERENCIA'")


def test_pg_evento_repetido_se_ignora(evento):
    e = evento
    primero = e['mandar'](eventId='evt_repetido')
    segundo = e['mandar'](eventId='evt_repetido', tipo='TRANSFERENCIA_FALLIDA')
    assert primero.json()['resultado'] == 'PROCESADO'
    validar_respuesta(segundo, 'post', PATH)
    assert (segundo.json()['resultado'], segundo.json()['estadoRetiro']) == ('DUPLICADO_IGNORADO', 'TRANSFERIDO')
    assert len(movimientos_resueltos(e)) == 1
    assert len(filas(e['pg'], 'SELECT * FROM salvabolsa.eventos_pasarela')) == 1


def test_pg_fallida_repetida_no_reprograma(evento):
    e = evento
    assert e['mandar'](eventId='evt_falla', **FALLIDA).status_code == 200
    proximo = operacion(e)['proximo_intento_at']
    e['tiempo'][0] = AHORA + timedelta(minutes=5)
    assert e['mandar'](eventId='evt_falla', **FALLIDA).json()['resultado'] == 'DUPLICADO_IGNORADO'
    assert operacion(e)['proximo_intento_at'] == proximo


@pytest.mark.parametrize('cambio,codigo', [
    ({'monto': 1}, (422, 'VALIDACION_ESQUEMA')),
    ({'referencia': None}, (404, 'RECURSO_NO_ENCONTRADO')),
])
def test_pg_evento_que_no_coincide(evento, cambio, codigo):
    e = evento
    cambio = {k: (str(uuid4()) if v is None else v) for k, v in cambio.items()}
    res = e['mandar'](**cambio)
    assert (res.status_code, res.json()['code']) == codigo
    assert not filas(e['pg'], 'SELECT * FROM salvabolsa.eventos_pasarela')
    assert transferencia(e)['estado'] == 'EN_TRANSFERENCIA' and not movimientos_resueltos(e)


def reintentar(e, monkeypatch, referencia):
    e['tiempo'][0] += timedelta(minutes=15)
    monkeypatch.setattr(pasarela, 'transferir', lambda **kw: referencia)
    assert retiros_fondos.enviar_pendientes() == 1
    assert operacion(e)['referencia_externa'] == referencia


def test_pg_reenvio_tras_nueva_referencia_se_ignora(evento, monkeypatch):
    e = evento
    assert e['mandar'](eventId='evt_falla', transferenciaId='tr_original', **FALLIDA).status_code == 200
    reintentar(e, monkeypatch, 'tr_nueva')
    res = e['mandar'](eventId='evt_falla', transferenciaId='tr_original', **FALLIDA)
    assert (res.status_code, res.json()['resultado']) == (200, 'DUPLICADO_IGNORADO')
    assert operacion(e)['referencia_externa'] == 'tr_nueva'


def test_pg_completada_con_la_referencia_del_reintento(evento, monkeypatch):
    e = evento
    assert e['mandar'](transferenciaId='tr_original', **FALLIDA).status_code == 200
    reintentar(e, monkeypatch, 'tr_original')
    res = e['mandar'](transferenciaId='tr_nueva')
    assert res.json()['estadoRetiro'] == 'TRANSFERIDO'
    assert operacion(e)['referencia_externa'] == 'tr_nueva'


def test_pg_completada_tras_reversion_queda_registrada(evento, caplog):
    e = evento
    e['tiempo'][0] = AHORA + timedelta(hours=24)
    assert e['mandar'](transferenciaId='tr_original', **FALLIDA).json()['estadoRetiro'] == 'FALLIDO_REVERTIDO'
    with caplog.at_level('ERROR', logger='app.servicios.eventos_transferencia'):
        res = e['mandar'](transferenciaId='tr_tardia')
    assert res.json()['estadoRetiro'] == 'FALLIDO_REVERTIDO'
    assert any('revertido' in r.getMessage() for r in caplog.records)
    assert operacion(e)['referencia_externa'] != 'tr_tardia'
    assert saldo(e) == e['retiro']['monto_clp']


def test_firma_vencida(monkeypatch):
    monkeypatch.setenv('SALVABOLSA_PASARELA_SECRETO', SECRETO)
    monkeypatch.setattr(psycopg, 'connect', MagicMock(side_effect=AssertionError('No debe conectar')))
    contenido = cuerpo()
    res = enviar(TestClient(app), contenido, firma(contenido, int(time.time()) - 301))
    assert (res.status_code, res.json()['code']) == (401, 'FIRMA_INVALIDA')


def test_cuerpo_invalido_firmado(monkeypatch):
    monkeypatch.setenv('SALVABOLSA_PASARELA_SECRETO', SECRETO)
    monkeypatch.setattr(psycopg, 'connect', MagicMock(side_effect=AssertionError('No debe conectar')))
    res = enviar(TestClient(app), cuerpo(moneda='USD'))
    assert (res.status_code, res.json()['code']) == (400, 'VALIDACION_ESQUEMA')
