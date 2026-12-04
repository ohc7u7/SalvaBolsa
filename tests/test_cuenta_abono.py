import pytest
from pydantic import ValidationError

from app.esquemas.finanzas import CuentaAbonoRequest
from app.nucleo.errores import ErrorAPI
from app.servicios import cuentas_abono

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
