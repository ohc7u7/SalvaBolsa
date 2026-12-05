from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.servicios import retiros_fondos
from test_carrito import AHORA, pg
from test_contrato_rutas import validar_respuesta
from test_credenciales import claves
from test_flujo_completo import flujo, idem
from test_retiros_fondos import clave_cuenta, fondos, solicitar, transferencia


PATH = '/comercios/me/finanzas'
BASE = '/api/v1' + PATH


@pytest.mark.parametrize('ruta', ['/resumen-semanal', '/saldo', '/movimientos'])
def test_lecturas_requieren_sesion_del_comercio(firmar, ruta):
    cliente = TestClient(app)
    for headers, codigo in [({}, 401), (firmar(uuid4(), rol='VECINO'), 403)]:
        respuesta = cliente.get(BASE + ruta, headers=headers)
        assert respuesta.status_code == codigo
        validar_respuesta(respuesta, 'get', PATH + ruta)


@pytest.mark.parametrize('params', [{'desde': '2026-02-29'}, {'hasta': '20261203'}, {'page': 2147483648},
                                    {'size': 0}, {'tipo': 'OTRO'}])
def test_movimientos_valida_filtros(firmar, params):
    respuesta = TestClient(app).get(BASE + '/movimientos', params=params, headers=firmar(uuid4(), uuid4()))
    assert respuesta.status_code == 400
    validar_respuesta(respuesta, 'get', PATH + '/movimientos')


def test_resumen_del_comercio_con_pagos_retiro_y_no_retiro(flujo):
    f = flujo
    cuenta, vecino = f.vecino()
    _, segundo = f.vecino()
    _, comercio = f.comercio()
    _, otro = f.comercio('10000014-8')
    _, publicacion = f.publicar(comercio)
    for headers in (vecino, segundo):
        pedido = f.agregar(publicacion, headers)
        assert f.evento(f.pagar(pedido, headers))['efecto'] == 'PEDIDO_CONFIRMADO'
        if headers == vecino:
            pedido_retirado = pedido['pedidoId']

    resumen = f.http('get', PATH + '/resumen-semanal', headers=comercio)
    assert resumen['bolsasVendidas'] == 2 and resumen['ingresosBrutosLiberados'] == 0
    assert len(resumen['retirosPendientesHoy']) == 2
    assert f.http('get', PATH + '/saldo', headers=comercio)['enCustodia'] == 5980
    assert f.http('get', PATH + '/movimientos', headers=otro)['meta']['totalItems'] == 0

    f.tiempo = AHORA.replace(hour=19)
    vecino = f.login(cuenta)
    credencial = f.http('get', f'/vecinos/me/pedidos/{pedido_retirado}/credencial',
                        headers=vecino, contrato='/vecinos/me/pedidos/{pedidoId}/credencial')
    validacion = f.http('post', '/comercios/me/validaciones-retiro', headers=comercio,
                        json={'metodo': 'QR', 'qrToken': credencial['qrToken']})
    f.http('post', '/comercios/me/validaciones-retiro/' + validacion['validacionId'] + '/confirmar',
           headers=idem(comercio), contrato='/comercios/me/validaciones-retiro/{validacionId}/confirmar')
    f.tiempo = AHORA.replace(hour=21)
    f.proceso('cierre/liquidar-no-retiro')

    resumen = f.http('get', PATH + '/resumen-semanal', headers=comercio, params={'fecha': '2026-12-06'})
    assert resumen == dict(semanaInicio='2026-11-30T00:00:00-03:00', semanaFin='2026-12-06T23:59:59-03:00',
                           ingresosBrutosLiberados=5083, bolsasVendidas=2, bolsasRetiradas=1, bolsasNoRetiradas=1,
                           retirosValidados={'cantidad': 1, 'montoLiberado': 2990},
                           compensacionesNoRetiro={'cantidad': 1, 'montoPedidos': 2990, 'montoLiberado': 2093},
                           retirosPendientesHoy=[])
    anterior = f.http('get', PATH + '/resumen-semanal', headers=comercio, params={'fecha': '2026-11-29'})
    assert anterior['ingresosBrutosLiberados'] == anterior['bolsasVendidas'] == 0
    listado = f.http('get', PATH + '/movimientos', headers=comercio,
                     params={'desde': '2026-12-03', 'hasta': '2026-12-03', 'size': 2})
    assert [item['tipo'] for item in listado['items']] == ['COMPENSACION_NO_RETIRO', 'LIBERACION']
    assert listado['meta'] == {'page': 0, 'size': 2, 'totalItems': 4, 'totalPages': 2}
    vacio = f.http('get', PATH + '/movimientos', headers=comercio, params={'page': 2, 'size': 2})
    assert vacio['items'] == [] and vacio['meta']['totalItems'] == 4
    error = f.http('get', PATH + '/movimientos', 422, comercio, params={'desde': '2026-12-04', 'hasta': '2026-12-03'})
    assert error['code'] == 'VENTANA_INVALIDA'
    f.contrato()


@pytest.mark.parametrize('confirmada', [False, True])
def test_saldo_y_movimientos_durante_transferencia(fondos, confirmada):
    cliente, headers = fondos['pg']['cliente'], fondos['headers']
    inicial = cliente.get(BASE + '/saldo', headers=headers)
    validar_respuesta(inicial, 'get', PATH + '/saldo')
    assert inicial.json()['retiroHabilitado'] and inicial.json()['disponible'] == 5433
    assert inicial.json()['cuentaAbono']['numeroEnmascarado'] == '****7890'
    assert solicitar(fondos).status_code == 201
    en_curso = cliente.get(BASE + '/saldo', headers=headers).json()
    assert not en_curso['retiroHabilitado'] and en_curso['enTransferencia'] == 5433 and en_curso['disponible'] == 0

    fila = transferencia(fondos)
    resolver = retiros_fondos.confirmar_transferencia if confirmada else retiros_fondos.revertir_transferencia
    with fondos['pg']['conectar']() as conn:
        resolver(conn, fila, AHORA)
    saldo = cliente.get(BASE + '/saldo', headers=headers).json()
    assert saldo['enTransferencia'] == 0
    assert (saldo['totalTransferido'], saldo['disponible']) == ((5433, 0) if confirmada else (0, 5433))
    cargo = cliente.get(BASE + '/movimientos', headers=headers, params={'tipo': 'TRANSFERENCIA'})
    validar_respuesta(cargo, 'get', PATH + '/movimientos')
    item, = cargo.json()['items']
    assert item['monto'] == -5433 and item['retiroFondosId'] == str(fila['id'])
    assert item['estadoFondos'] == ('TRANSFERIDO' if confirmada else 'EN_TRANSFERENCIA')
    reversa = cliente.get(BASE + '/movimientos', headers=headers, params={'tipo': 'REVERSA_TRANSFERENCIA'}).json()
    assert [item['monto'] for item in reversa['items']] == ([] if confirmada else [5433])


def test_saldo_y_solicitud_comparten_umbral_configurado(fondos):
    with fondos['pg']['conectar']() as conn:
        conn.execute("""INSERT INTO salvabolsa.politicas_negocio
            (vigente_desde, umbral_transferencia_clp, regla_credencial_comercial)
            VALUES (%s, 6000, '^[0-9]{4,10}$')""", (AHORA,))
    respuesta = fondos['pg']['cliente'].get(BASE + '/saldo', headers=fondos['headers'])
    assert respuesta.status_code == 200
    assert respuesta.json()['umbralRetiro'] == 6000 and not respuesta.json()['retiroHabilitado']
    retiro = solicitar(fondos)
    assert retiro.status_code == 422 and retiro.json()['code'] == 'SALDO_INSUFICIENTE'
