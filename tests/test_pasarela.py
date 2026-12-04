from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from app.integraciones import pasarela


def argumentos():
    return dict(pago_id=uuid4(), idempotencia=uuid4(), numero_pedido='P-20261203-0001',
                monto=2990, vence_at=datetime.now(timezone.utc), url_retorno='salvabolsa://pedidos')


@pytest.mark.parametrize('configuracion', [None, '', 'real', 'SIMULADOR'])
def test_no_configurada(monkeypatch, configuracion):
    if configuracion is None:
        monkeypatch.delenv('SALVABOLSA_PASARELA', raising=False)
    else:
        monkeypatch.setenv('SALVABOLSA_PASARELA', configuracion)
    with pytest.raises(pasarela.ErrorPasarela):
        pasarela.crear_sesion(**argumentos())


def test_determinismo_concurrente_y_url_recuperable(monkeypatch):
    monkeypatch.setenv('SALVABOLSA_PASARELA', 'simulador')
    monkeypatch.delenv('SALVABOLSA_PASARELA_URL', raising=False)
    args = argumentos()
    with ThreadPoolExecutor(max_workers=2) as pool:
        resultados = list(pool.map(lambda _: pasarela.crear_sesion(**args), range(2)))
    a, b = resultados
    assert a == b and a.sesion_id.startswith('ps_')
    assert a.url == 'https://certificacion.pasarela.example/checkout/' + a.sesion_id
    assert pasarela.url_sesion(a.sesion_id) == a.url
    assert pasarela.crear_sesion(**(args | {'idempotencia': uuid4()})).sesion_id != a.sesion_id
    assert pasarela.PROVEEDOR == 'SIMULADOR'
    monkeypatch.setenv('SALVABOLSA_PASARELA_URL', 'https://prueba.example/pagar/')
    assert pasarela.url_sesion(a.sesion_id) == 'https://prueba.example/pagar/' + a.sesion_id


def test_respuesta_perdida_no_cambia_sesion(monkeypatch):
    monkeypatch.setenv('SALVABOLSA_PASARELA', 'simulador')
    args = argumentos()
    perdida = pasarela.crear_sesion(**args)
    assert pasarela.crear_sesion(**args) == perdida
