from decimal import Decimal, ROUND_HALF_UP


def condiciones_de_compra(valor_minimo, precio, disponibles, fin_venta, ahora):
    """Calcula los importes que ve el vecino y si puede agregar la bolsa."""
    ahorro = valor_minimo - precio
    porcentaje = Decimal(100 * ahorro) / valor_minimo
    return {
        "ahorroMinimo": ahorro,
        "descuentoPorcentaje": int(porcentaje.to_integral_value(rounding=ROUND_HALF_UP)),
        "agregable": disponibles > 0 and ahora < fin_venta,
    }
