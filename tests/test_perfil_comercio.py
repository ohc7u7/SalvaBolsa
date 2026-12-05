from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import app
from test_carrito import pg
from test_contrato_rutas import validar_respuesta
from test_credenciales import claves
from test_flujo_completo import flujo
from test_retiros_fondos import DATOS_CUENTA, clave_cuenta, fondos, solicitar


PATH = '/comercios/me'
BASE = '/api/v1' + PATH


@pytest.mark.parametrize('metodo', ['get', 'patch'])
def test_perfil_requiere_sesion_del_comercio(firmar, metodo):
    cliente = TestClient(app)
    for headers, codigo in [({}, 401), (firmar(uuid4(), rol='VECINO'), 403)]:
        respuesta = cliente.request(metodo, BASE, headers=headers, json={'nombreComercial': 'Local'})
        assert respuesta.status_code == codigo
        validar_respuesta(respuesta, metodo, PATH)


@pytest.mark.parametrize('cuerpo', [{}, {'direccion': None}, {'horaCierre': '25:00'},
                                    {'nombreComercial': '   '}, {'direccion': 'una\x00calle'},
                                    {'comercioId': str(uuid4())}])
def test_patch_rechaza_formato_invalido(firmar, cuerpo):
    respuesta = TestClient(app).patch(BASE, headers=firmar(uuid4(), uuid4()), json=cuerpo)
    assert respuesta.status_code == 400
    validar_respuesta(respuesta, 'patch', PATH)


def test_perfil_actualiza_ubicacion_y_horario_solo_del_local(flujo):
    f = flujo
    _, comercio = f.comercio()
    _, otro = f.comercio('10000014-8')
    inicial = f.http('get', PATH, headers=comercio)
    ajeno = f.http('get', PATH, headers=otro)
    assert inicial['comercioId'] != ajeno['comercioId'] and 'cuentaAbono' not in inicial

    cambios = {'nombreComercial': 'Nuevo local', 'direccion': 'Av. Maquehue 100',
               'comuna': 'PADRE_LAS_CASAS', 'telefonoContacto': '+56998765432', 'horaCierre': '20:00',
               'horarioHabitualRetiro': {'inicio': '18:00', 'fin': '20:00'}}
    actualizado = f.http('patch', PATH, headers=comercio, json=cambios)
    assert all(actualizado[campo] == valor for campo, valor in cambios.items())
    assert actualizado['ubicacion'] != inicial['ubicacion']
    assert f.http('get', PATH, headers=otro) == ajeno

    for cambios, codigo in [
        ({'horaCierre': '19:59'}, 'HORARIO_POSTERIOR_AL_CIERRE'),
        ({'horarioHabitualRetiro': {'inicio': '20:00', 'fin': '20:00'}}, 'VENTANA_INVALIDA'),
        ({'direccion': 'Inexistente'}, 'DIRECCION_NO_ENCONTRADA'),
        ({'direccion': 'Centro, Lautaro'}, 'FUERA_DE_ZONA_PILOTO'),
    ]:
        error = f.http('patch', PATH, 422, comercio, json=cambios)
        assert error['code'] == codigo
    assert f.http('get', PATH, headers=comercio) == actualizado
    f.contrato()


def test_perfil_enmascara_cuenta_y_restringe_solo_cambios_efectivos(fondos):
    cliente, headers = fondos['pg']['cliente'], fondos['headers']
    perfil = cliente.get(BASE, headers=headers)
    assert perfil.status_code == 200 and perfil.json()['cuentaAbono']['numeroEnmascarado'] == '****7890'
    assert DATOS_CUENTA['numeroCuenta'] not in perfil.text and DATOS_CUENTA['rutTitular'] not in perfil.text
    permitir = cliente.patch(BASE, headers=headers, json={'horaCierre': '23:00', 'nombreComercial': 'Permitido'})
    assert permitir.status_code == 200 and permitir.json()['nombreComercial'] == 'Permitido'
    conflicto = cliente.patch(BASE, headers=headers, json={'horaCierre': '22:30', 'nombreComercial': 'Revertido'})
    assert conflicto.status_code == 409 and conflicto.json()['code'] == 'CAMBIO_RESTRINGIDO'
    validar_respuesta(conflicto, 'patch', PATH)
    with fondos['pg']['conectar']() as conn:
        conn.execute("UPDATE salvabolsa.pedidos SET estado='RETIRADO' WHERE comercio_id=%s", (fondos['cid'],))
    assert solicitar(fondos).status_code == 201
    en_transferencia = cliente.patch(BASE, headers=headers, json={'direccion': 'Una nueva dirección'})
    assert en_transferencia.status_code == 409
    assert en_transferencia.json()['details'][0]['motivo'] == 'Retiro de fondos EN_TRANSFERENCIA'
    assert cliente.get(BASE, headers=headers).json() == permitir.json()
