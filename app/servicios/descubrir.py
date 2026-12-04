import unicodedata

from app.servicios.detalle_publicacion import condiciones_de_compra
from app.esquemas.categorias import CODIGO_POR_CATEGORIA
from . import reloj
from .geo import comuna_api, distancia_metros, origen_busqueda


def normalizar(texto):
    return "".join(c for c in unicodedata.normalize("NFD", texto.casefold())
                   if not unicodedata.combining(c))


def cercanas(conn, claims, lat, lng, comuna, radio, categorias, q, page, size):
    lat, lng, origen = origen_busqueda(conn, claims, lat, lng, comuna)
    ahora = reloj.ahora(conn)
    filas = conn.execute("""
        SELECT p.id, p.nombre, p.precio_clp, p.valor_minimo_clp,
               p.inicio_at, p.fin_at, p.limite_retiro_at, p.cierre_at,
               c.id AS comercio_id, c.nombre AS comercio_nombre, c.direccion,
               c.comuna, c.latitud, c.longitud, cat.nombre AS categoria,
               stock.disponibles
          FROM salvabolsa.publicaciones p
          JOIN salvabolsa.comercios c ON c.id=p.comercio_id
          JOIN salvabolsa.usuarios u ON u.id=c.usuario_id
          JOIN salvabolsa.categorias cat ON cat.id=p.categoria_id
          JOIN (SELECT publicacion_id, count(*) AS disponibles
                  FROM salvabolsa.bolsas WHERE estado='DISPONIBLE'
                 GROUP BY publicacion_id) stock ON stock.publicacion_id=p.id
         WHERE p.fin_at > %s AND u.estado IN ('ACTIVA', 'BLOQUEADA')
    """, (ahora,)).fetchall()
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
        items.append({
            "publicacionId": str(fila["id"]), "nombre": fila["nombre"], "categoria": categoria,
            "comercio": {"comercioId": str(fila["comercio_id"]), "nombreComercial": fila["comercio_nombre"],
                         "direccion": fila["direccion"], "comuna": comuna_api(fila["comuna"]),
                         "ubicacion": {"lat": float(fila["latitud"]), "lng": float(fila["longitud"])}},
            "distanciaMetros": distancia, "bolsasDisponibles": int(fila["disponibles"]),
            "precioRemate": int(fila["precio_clp"]), "valorMinimoGarantizado": int(fila["valor_minimo_clp"]),
            "descuentoPorcentaje": condiciones["descuentoPorcentaje"],
            "ventana": {campo: fila[columna].astimezone(reloj.SANTIAGO).isoformat()
                        for campo, columna in (("inicio", "inicio_at"), ("fin", "fin_at"),
                                               ("limiteRetiro", "limite_retiro_at"), ("corteCierre", "cierre_at"))},
        })
    items.sort(key=lambda item: (item["distanciaMetros"], item["publicacionId"]))
    total = len(items)
    return {"items": items[page * size:(page + 1) * size],
            "meta": {"page": page, "size": size, "totalItems": total, "totalPages": (total + size - 1) // size},
            "origenUbicacion": origen, "horaServidor": ahora.astimezone(reloj.SANTIAGO).isoformat()}
