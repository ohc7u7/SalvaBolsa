from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.esquemas.finanzas import CuentaAbonoRequest
from app.main import app
from app.nucleo.errores import ErrorAPI
from app.servicios import cuentas_abono
from test_carrito import filas, pg  # noqa: F401
from test_contrato_rutas import validar_respuesta
from test_retiros_fondos import clave_cuenta, fondos, simultaneas, solicitar  # noqa: F401

DATOS = dict(titular='Panadería Los Aromos SpA', rutTitular='76543210-3', banco='Banco del Estado de Chile',
             tipoCuenta='CORRIENTE', numeroCuenta='00012344821')


@pytest.mark.parametrize('cambio', [
    {'titular': ''}, {'titular': '   '}, {'titular': 'a\x00b'}, {'titular': 'a' * 101},
    {'rutTitular': '76.543.210-3'}, {'rutTitular': '765432103'}, {'rutTitular': '123456-7'},
    {'banco': ''}, {'banco': 'b\x00'}, {'tipoCuenta': 'OTRA'},
    {'numeroCuenta': '12345'}, {'numeroCuenta': '1' * 21}, {'numeroCuenta': '1234-5678'},
    {'numeroCuenta': 12345678}, {'extra': 'x'},
])
def test_formato_invalido(cambio):
    with pytest.raises(ValidationError):
        CuentaAbonoRequest.model_validate(DATOS | cambio)


def test_faltan_campos():
    for campo in DATOS:
        with pytest.raises(ValidationError):
            CuentaAbonoRequest.model_validate({k: v for k, v in DATOS.items() if k != campo})


def test_digito_verificador_invalido():
    with pytest.raises(ErrorAPI) as exc:
        cuentas_abono.validar(CuentaAbonoRequest.model_validate(DATOS | {'rutTitular': '76543210-4'}))
    assert (exc.value.estado, exc.value.codigo) == (422, 'RUT_INVALIDO')
    assert exc.value.detalles[0]['campo'] == 'rutTitular'


def test_datos_normalizados():
    datos = cuentas_abono.validar(CuentaAbonoRequest.model_validate(DATOS | {'rutTitular': '05126665-k'}))
    assert datos == DATOS | {'rutTitular': '5126665-K'}


PATH = '/comercios/me/cuenta-abono'
BASE = '/api/v1' + PATH


@pytest.mark.parametrize('rol,codigo', [(None, 401), ('VECINO', 403)])
def test_401_403(firmar, rol, codigo):
    headers = {} if rol is None else firmar(uuid4(), rol=rol)
    res = TestClient(app).put(BASE, json=DATOS, headers=headers)
    assert res.status_code == codigo


def test_400(firmar):
    res = TestClient(app).put(BASE, json=DATOS | {'numeroCuenta': 'abc'}, headers=firmar(uuid4(), uuid4()))
    assert (res.status_code, res.json()['code']) == (400, 'VALIDACION_ESQUEMA')


@pytest.fixture
def cuenta(pg, clave_cuenta, firmar):
    def nuevo():
        cid = pg['nuevo_comercio']()[0]
        with pg['conectar']() as conn:
            uid = conn.execute('SELECT usuario_id FROM salvabolsa.comercios WHERE id=%s', (cid,)).fetchone()['usuario_id']
        return dict(cid=cid, uid=uid, headers=firmar(uid, cid))
    return dict(pg=pg, nuevo=nuevo, **nuevo())


def registrar(e, datos=None, comercio=None):
    return e['pg']['cliente'].put(BASE, json=datos or DATOS, headers=(comercio or e)['headers'])


def cuentas(e, cid=None):
    return filas(e['pg'], 'SELECT * FROM salvabolsa.cuentas_abono WHERE comercio_id=%s ORDER BY creada_at,id',
                 (cid or e['cid'],))


def test_pg_registra_cifrada_y_enmascarada(cuenta):
    res = registrar(cuenta)
    validar_respuesta(res, 'put', PATH)
    assert res.json() == dict(titular=DATOS['titular'], banco=DATOS['banco'], tipoCuenta='CORRIENTE',
                              numeroEnmascarado='****4821')
    fila, = cuentas(cuenta)
    assert fila['desactivada_at'] is None and fila['ultimos_4'] == '4821'
    assert DATOS['numeroCuenta'].encode() not in bytes(fila['datos_cifrados'])
    assert cuentas_abono.descifrar(fila) == DATOS
    assert filas(cuenta['pg'], "SELECT * FROM salvabolsa.auditoria WHERE entidad='cuentas_abono' AND entidad_id=%s",
                 (str(fila['id']),))


def test_pg_habilita_el_retiro_de_fondos(fondos):
    e = fondos
    with e['pg']['conectar']() as conn:
        conn.execute('DELETE FROM salvabolsa.cuentas_abono WHERE comercio_id=%s', (e['cid'],))
    assert solicitar(e).json()['code'] == 'SIN_CUENTA_ABONO'
    assert registrar(e).status_code == 200
    res = solicitar(e)
    assert res.status_code == 201
    assert res.json()['cuentaDestino']['numeroEnmascarado'] == '****4821'


NUEVOS = DATOS | dict(titular='Otro titular', rutTitular='5126665-K', banco='Banco nuevo',
                      tipoCuenta='VISTA', numeroCuenta='99887766')


def test_pg_reemplaza_y_conserva_la_anterior(cuenta):
    assert registrar(cuenta).status_code == 200
    res = registrar(cuenta, NUEVOS)
    assert res.status_code == 200
    assert res.json() == dict(titular='Otro titular', banco='Banco nuevo', tipoCuenta='VISTA',
                              numeroEnmascarado='****7766')
    anterior, actual = cuentas(cuenta)
    assert anterior['desactivada_at'] is not None and actual['desactivada_at'] is None
    assert cuentas_abono.descifrar(anterior) == DATOS
    assert cuentas_abono.descifrar(actual) == NUEVOS


def test_pg_retiro_anterior_conserva_su_cuenta(fondos):
    e = fondos
    assert solicitar(e).status_code == 201
    retiro = e['pg']['cliente'].get('/api/v1/comercios/me/finanzas/retiros-fondos', headers=e['headers'])
    retiro_id = retiro.json()['items'][0]['retiroFondosId']
    with e['pg']['conectar']() as conn:
        conn.execute("UPDATE salvabolsa.transferencias SET estado='TRANSFERIDO',confirmada_at=now()")
        conn.execute("UPDATE salvabolsa.pedidos SET estado='RETIRADO' WHERE comercio_id=%s", (e['cid'],))
    assert registrar(e, NUEVOS).status_code == 200
    detalle = e['pg']['cliente'].get('/api/v1/comercios/me/finanzas/retiros-fondos/' + retiro_id,
                                     headers=e['headers'])
    assert detalle.json()['cuentaDestino']['numeroEnmascarado'] == '****7890'


def assert_restringido(res, motivo, valor):
    assert (res.status_code, res.json()['code']) == (409, 'CAMBIO_RESTRINGIDO')
    assert res.json()['details'] == [dict(campo='cuentaAbono', motivo=motivo, valor=valor)]


def test_pg_restringe_con_pedidos_pendientes(fondos):
    e = fondos
    assert filas(e['pg'], "SELECT * FROM salvabolsa.pedidos WHERE comercio_id=%s AND estado='CONFIRMADO'",
                 (e['cid'],))
    assert_restringido(registrar(e, NUEVOS), 'Pedidos pendientes de retiro', '1')
    original, = cuentas(e)
    assert original['id'] == e['cuenta']['id'] and original['desactivada_at'] is None


def test_pg_restringe_con_retiro_en_curso(fondos):
    e = fondos
    assert solicitar(e).status_code == 201
    retiro = filas(e['pg'], 'SELECT id FROM salvabolsa.transferencias')[0]['id']
    with e['pg']['conectar']() as conn:
        conn.execute("UPDATE salvabolsa.pedidos SET estado='RETIRADO' WHERE comercio_id=%s", (e['cid'],))
    assert_restringido(registrar(e, NUEVOS), 'Retiro de fondos EN_TRANSFERENCIA', str(retiro))
    assert len(cuentas(e)) == 1


def test_pg_primera_cuenta_con_pedidos_pendientes(fondos):
    e = fondos
    with e['pg']['conectar']() as conn:
        conn.execute('DELETE FROM salvabolsa.cuentas_abono WHERE comercio_id=%s', (e['cid'],))
    assert registrar(e).status_code == 200


def test_pg_cada_comercio_registra_solo_la_suya(cuenta):
    otro = cuenta['nuevo']()
    assert registrar(cuenta).status_code == 200
    assert registrar(cuenta, NUEVOS, comercio=otro).status_code == 200
    assert [cuentas_abono.descifrar(f) for f in cuentas(cuenta)] == [DATOS]
    assert [cuentas_abono.descifrar(f) for f in cuentas(cuenta, otro['cid'])] == [NUEVOS]


@pytest.mark.parametrize('previa', [False, True])
def test_pg_registros_simultaneos(cuenta, previa):
    if previa:
        assert registrar(cuenta).status_code == 200
    resultados = simultaneas(lambda: registrar(cuenta, DATOS), lambda: registrar(cuenta, NUEVOS))
    assert [r.status_code for r in resultados] == [200, 200]
    activas = [f for f in cuentas(cuenta) if f['desactivada_at'] is None]
    assert len(activas) == 1 and len(cuentas(cuenta)) == 2 + previa
