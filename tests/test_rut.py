import pytest

from app.servicios.rut import normalizar


@pytest.mark.parametrize("valor,esperado", [
    ("10000004-0", "10000004-0"), ("10000013-K", "10000013-K"),
    ("10000013-k", "10000013-K"), ("01234567-4", "1234567-4"),
])
def test_modulo_11_y_normalizacion(valor, esperado):
    assert normalizar(valor) == esperado


@pytest.mark.parametrize("valor", ["10000004-1", "10.000.004-0", "100000130", "123", "10000013-X"])
def test_rut_invalido(valor):
    with pytest.raises(ValueError):
        normalizar(valor)
