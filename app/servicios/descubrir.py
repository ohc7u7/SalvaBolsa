import unicodedata

from app.repositorios.catalogo import publicaciones_cercanas

from app.servicios.detalle_publicacion import condiciones_de_compra, tarjeta_publica
from app.esquemas.categorias import CODIGO_POR_CATEGORIA
from . import reloj
from .geo import distancia_metros, origen_busqueda


def normalizar(texto):
    return "".join(c for c in unicodedata.normalize("NFD", texto.casefold())
                   if not unicodedata.combining(c))


def cercanas(conn, claims, lat, lng, comuna, radio, categorias, q, page, size):
    lat, lng, origen = origen_busqueda(conn, claims, lat, lng, comuna)
    ahora = reloj.ahora(conn)
    filas = publicaciones_cercanas(conn, ahora)
    texto = normalizar((q or "").strip())
    items = []
    for fila in filas:
        categoria = CODIGO_POR_CATEGORIA[fila["categoria"]]
        if categorias and categoria not in categorias:
            continue
        if texto and not any(texto in normalizar(fila[campo]) for campo in ("comercio_nombre", "categoria")):
            continue
        distancia = distancia_metros(lat, lng, fila["latitud"], fila["longitud"])
        if radio is not None and distancia > radio:
            continue
        condiciones = condiciones_de_compra(fila["valor_minimo_clp"], fila["precio_clp"],
                                            fila["disponibles"], fila["fin_at"], ahora)
        tarjeta = tarjeta_publica(fila, condiciones)
        tarjeta["distanciaMetros"] = distancia
        items.append(tarjeta)
    items.sort(key=lambda item: (item["distanciaMetros"], item["publicacionId"]))
    total = len(items)
    return {"items": items[page * size:(page + 1) * size],
            "meta": {"page": page, "size": size, "totalItems": total, "totalPages": (total + size - 1) // size},
            "origenUbicacion": origen, "horaServidor": ahora.astimezone(reloj.SANTIAGO).isoformat()}
