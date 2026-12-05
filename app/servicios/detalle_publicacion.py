import json
from decimal import Decimal, ROUND_HALF_UP

from ..esquemas.categorias import CODIGO_POR_CATEGORIA
from ..nucleo.conexion import conexion
from ..nucleo.errores import ErrorAPI
from ..repositorios.catalogo import detalle_publico
from . import reloj
from .geo import comuna_api, distancia_metros, origen_busqueda


def condiciones_de_compra(valor_minimo, precio, disponibles, fin_venta, ahora):
    """Calcula los importes que ve el vecino y si puede agregar la bolsa."""
    ahorro = valor_minimo - precio
    porcentaje = Decimal(100 * ahorro) / valor_minimo
    return {
        "ahorroMinimo": ahorro,
        "descuentoPorcentaje": int(porcentaje.to_integral_value(rounding=ROUND_HALF_UP)),
        "agregable": disponibles > 0 and ahora < fin_venta,
    }


def tarjeta_publica(fila, condiciones):
    return {
        "publicacionId": str(fila["id"]), "nombre": fila["nombre"], "categoria": CODIGO_POR_CATEGORIA[fila["categoria"]],
        "comercio": {"comercioId": str(fila["comercio_id"]), "nombreComercial": fila["comercio_nombre"],
                     "direccion": fila["direccion"], "comuna": comuna_api(fila["comuna"]),
                     "ubicacion": {"lat": float(fila["latitud"]), "lng": float(fila["longitud"])}},
        "bolsasDisponibles": int(fila["disponibles"]),
        "precioRemate": int(fila["precio_clp"]), "valorMinimoGarantizado": int(fila["valor_minimo_clp"]),
        "descuentoPorcentaje": condiciones["descuentoPorcentaje"],
        "ventana": {campo: fila[columna].astimezone(reloj.SANTIAGO).isoformat()
                    for campo, columna in (("inicio", "inicio_at"), ("fin", "fin_at"),
                                           ("limiteRetiro", "limite_retiro_at"), ("corteCierre", "cierre_at"))},
    }


def obtener(publicacion_id, claims, lat, lng, comuna):
    with conexion() as conn:
        origen = origen_busqueda(conn, claims, lat, lng, comuna, exigir=False, validar_zona=False)
        fila = detalle_publico(conn, publicacion_id)
        if fila is None:
            raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró la publicación.")
        ahora = reloj.ahora(conn)

    if ahora >= fila["fin_at"]:
        fila["disponibles"] = 0
    condiciones = condiciones_de_compra(fila["valor_minimo_clp"], fila["precio_clp"],
                                        fila["disponibles"], fila["fin_at"], ahora)
    detalle = tarjeta_publica(fila, condiciones)
    if origen:
        detalle["distanciaMetros"] = distancia_metros(origen[0], origen[1], fila["latitud"], fila["longitud"])
    limite = fila["limite_retiro_at"].astimezone(reloj.SANTIAGO).strftime("%H:%M")
    cierre = fila["cierre_at"].astimezone(reloj.SANTIAGO).strftime("%H:%M")
    return detalle | condiciones | {
        "descripcionContenido": fila["contenido_posible"], "alergenos": json.loads(fila["alergenos"]),
        "avisos": {
            "contenidoSorpresa": "El contenido exacto es sorpresa. Se garantiza el valor mínimo informado.",
            "reglaNoRetiro": (f"Si no retiras antes de las {limite}, al cierre del local ({cierre}) "
                              "se reembolsa el 30 % al vecino, se compensa al comercio con el 70 % "
                              "y se descarta el producto."),
            "sinCancelacion": "Una vez pagada, la compra no puede cancelarse.",
        },
    }
