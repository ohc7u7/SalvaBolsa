from datetime import datetime, timedelta, timezone

import pytest

from app.servicios.detalle_publicacion import condiciones_de_compra


@pytest.mark.parametrize("valor,precio,descuento", [(9500, 2990, 69), (8000, 3000, 63)])
def test_ahorro_y_descuento_en_pesos(valor, precio, descuento):
    fin = datetime.now(timezone.utc)
    datos = condiciones_de_compra(valor, precio, 2, fin, fin - timedelta(minutes=1))
    assert datos["ahorroMinimo"] == valor - precio
    assert datos["descuentoPorcentaje"] == descuento
    assert datos["agregable"] is True


def test_sin_stock_o_venta_terminada():
    fin = datetime.now(timezone.utc)
    assert not condiciones_de_compra(9500, 2990, 0, fin, fin - timedelta(minutes=1))["agregable"]
    assert not condiciones_de_compra(9500, 2990, 1, fin, fin + timedelta(seconds=1))["agregable"]
