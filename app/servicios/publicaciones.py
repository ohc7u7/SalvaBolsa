from datetime import datetime, timedelta

from app.servicios.detalle_publicacion import condiciones_de_compra
from app.esquemas.publicaciones import PublicacionBorrador, PublicacionComercio
from app.esquemas.categorias import CODIGO_POR_CATEGORIA
from app.nucleo.errores import ErrorAPI
from app.servicios.compras_pagos import ESTADO_API
from . import auditoria, idempotencia, reloj

DECLARACION_VERSION = "1.0"
ESTADOS_BOLSA = ("disponible", "reservada", "retirada", "expirada", "despublicada")
CONTEOS_SQL = """
    SELECT count(*) AS total,
           count(*) FILTER (WHERE estado='DISPONIBLE') AS disponible,
           count(*) FILTER (WHERE estado='RESERVADA') AS reservada,
           count(*) FILTER (WHERE estado='RETIRADA') AS retirada,
           count(*) FILTER (WHERE estado='EXPIRADA') AS expirada,
           count(*) FILTER (WHERE estado='DESPUBLICADA') AS despublicada
    FROM salvabolsa.bolsas WHERE publicacion_id=p.id
"""


def comprobar_propiedad(fila, comercio, recurso):
    if fila is None:
        raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", f"No se encontró {recurso}.")
    if fila["comercio_id"] != comercio:
        raise ErrorAPI(403, "RECURSO_AJENO", f"{recurso.capitalize()} pertenece a otro comercio.")


def regla(codigo, campo, motivo, valor):
    raise ErrorAPI(422, codigo, motivo, [{"campo": campo, "motivo": motivo, "valor": str(valor)}])


def validar(datos, politica, cierre_habitual, instante):
    inicio = datos.ventanaInicio.astimezone(reloj.SANTIAGO)
    fin = datos.ventanaFin.astimezone(reloj.SANTIAGO)
    cierre = datetime.combine(instante.date(), cierre_habitual, tzinfo=reloj.SANTIAGO)
    if datos.precioRemate * 100 > datos.valorMinimoGarantizado * (100 - politica["descuento_min_pct"]):
        regla("DESCUENTO_INSUFICIENTE", "precioRemate", "El descuento es inferior al mínimo requerido.", datos.precioRemate)
    if inicio.date() != instante.date() or fin.date() != instante.date() or inicio >= fin or fin <= instante:
        regla("VENTANA_INVALIDA", "ventanaFin", "Ingresa un horario válido para hoy.", fin.isoformat())
    if fin > cierre:
        regla("VENTANA_POSTERIOR_AL_CIERRE", "ventanaFin", "Posterior a la hora de cierre.", fin.isoformat())
    if hasattr(datos, "declaracionSanitaria") and not datos.declaracionSanitaria:
        regla("DECLARACION_SANITARIA_REQUERIDA", "declaracionSanitaria", "Debe ser true", "false")
    return dict(inicio=inicio, fin=fin, corteCierre=cierre,
                limiteRetiro=min(fin + timedelta(minutes=politica["tolerancia_min"]), cierre))


def preparar(conn, comercio, datos):
    plantilla = conn.execute("""
        SELECT p.*, c.nombre AS categoria FROM salvabolsa.plantillas_bolsa p
        JOIN salvabolsa.categorias c ON c.id=p.categoria_id
        WHERE p.id=%s FOR SHARE OF p
    """, (datos.plantillaId,)).fetchone()
    comprobar_propiedad(plantilla, comercio, "la plantilla")
    if plantilla["archivada_at"] is not None:
        raise ErrorAPI(409, "TRANSICION_NO_PERMITIDA", "No es posible publicar una plantilla archivada.")
    local = conn.execute("SELECT usuario_id, cierre_habitual FROM salvabolsa.comercios WHERE id=%s", (comercio,)).fetchone()
    if local is None:
        raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró el comercio.")
    instante = reloj.ahora(conn)
    politica = politica_vigente(conn, instante)
    ventana = validar(datos, politica, local["cierre_habitual"], instante)
    return plantilla, local, politica, instante, ventana


def politica_vigente(conn, instante):
    politica = conn.execute("""
        SELECT * FROM salvabolsa.politicas_negocio WHERE vigente_desde <= %s
        ORDER BY vigente_desde DESC, id LIMIT 1
    """, (instante,)).fetchone()
    if politica is None or politica["comision_pct"] != int(politica["comision_pct"]):
        raise ErrorAPI(500, "ERROR_INTERNO", "No fue posible aplicar la política de publicación.")
    return politica


def resumen_plantilla(fila, plantilla_id):
    return dict(plantillaId=plantilla_id, nombre=fila["nombre"], categoria=CODIGO_POR_CATEGORIA[fila["categoria"]])


def previsualizar(conn, comercio, datos):
    plantilla, _, politica, instante, ventana = preparar(conn, comercio, datos)
    calculo = condiciones_de_compra(datos.valorMinimoGarantizado, datos.precioRemate, datos.cantidad,
                                   ventana["fin"], instante)
    return dict(borrador=PublicacionBorrador.model_validate(datos.model_dump()),
                plantilla=resumen_plantilla(plantilla, datos.plantillaId),
                descuentoPorcentaje=calculo["descuentoPorcentaje"], ahorroMinimo=calculo["ahorroMinimo"],
                ventana=ventana, totalPotencial=datos.cantidad * datos.precioRemate,
                comisionPorcentaje=int(politica["comision_pct"]))


def publicar(conn, comercio, datos, clave=None):
    def accion():
        plantilla, local, politica, instante, ventana = preparar(conn, comercio, datos)
        nueva = conn.execute("""
            INSERT INTO salvabolsa.publicaciones
                (comercio_id, plantilla_id, categoria_id, politica_id, nombre, contenido_posible,
                 alergenos, precio_clp, valor_minimo_clp, cantidad_inicial, fecha_local, inicio_at,
                 fin_at, cierre_at, limite_retiro_at, declaracion_version, declaracion_aceptada_at, creada_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id
        """, (comercio, datos.plantillaId, plantilla["categoria_id"], politica["id"], plantilla["nombre"],
              plantilla["contenido_posible"], plantilla["alergenos"], datos.precioRemate,
              datos.valorMinimoGarantizado, datos.cantidad, instante.date(), ventana["inicio"],
              ventana["fin"], ventana["corteCierre"], ventana["limiteRetiro"], DECLARACION_VERSION,
              instante, instante)).fetchone()["id"]
        conn.execute("""
            INSERT INTO salvabolsa.bolsas (publicacion_id, estado)
            SELECT %s, 'DISPONIBLE' FROM generate_series(1, %s)
        """, (nueva, datos.cantidad))
        auditoria.registrar(conn, actor_tipo="COMERCIO", actor_usuario_id=local["usuario_id"],
                            accion="PUBLICAR_BOLSAS", entidad="publicaciones", entidad_id=nueva,
                            despues={"estado": "DISPONIBLE", "cantidad": datos.cantidad},
                            monto_clp=datos.cantidad * datos.precioRemate)
        resultado = PublicacionComercio.model_validate(obtener(conn, comercio, nueva))
        return 201, resultado.model_dump(mode="json")

    if clave is None:
        estado, cuerpo = accion()
        return idempotencia.Respuesta(estado, cuerpo, False)
    local = conn.execute("SELECT usuario_id FROM salvabolsa.comercios WHERE id=%s", (comercio,)).fetchone()
    if local is None:
        raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró el comercio.")
    return idempotencia.ejecutar(conn, usuario_id=local["usuario_id"], operacion="publicarBolsas", clave=clave,
                                cuerpo=datos.model_dump(mode="json"), accion=accion)


def ventana_publicacion(fila):
    return {nombre: fila[columna].astimezone(reloj.SANTIAGO) for nombre, columna in
            (("inicio", "inicio_at"), ("fin", "fin_at"), ("limiteRetiro", "limite_retiro_at"), ("corteCierre", "cierre_at"))}


def conteo(fila):
    return {campo: fila[campo] for campo in ("total", *ESTADOS_BOLSA)}


def nombre_abreviado(nombre):
    partes = nombre.split()
    if not partes:
        return ""
    return partes[0] + (" " + partes[1][0] + "." if len(partes) > 1 else "")


def presentar(fila, instante, pedidos):
    calculo = condiciones_de_compra(fila["valor_minimo_clp"], fila["precio_clp"], fila["disponible"], fila["fin_at"], instante)
    return dict(publicacionId=fila["id"], plantilla=resumen_plantilla(fila, fila["plantilla_id"]),
                precioRemate=fila["precio_clp"], valorMinimoGarantizado=fila["valor_minimo_clp"],
                descuentoPorcentaje=calculo["descuentoPorcentaje"], ventana=ventana_publicacion(fila),
                conteo=conteo(fila), ventaAbierta=instante < fila["fin_at"],
                totalPotencial=fila["cantidad_inicial"] * fila["precio_clp"], pedidosConfirmados=pedidos,
                creadaEn=fila["creada_at"].astimezone(reloj.SANTIAGO))


def pedidos_confirmados(conn, ids, comercio):
    resultado = {pid: [] for pid in ids}
    if not ids:
        return resultado
    filas = conn.execute("""
        SELECT d.publicacion_id, p.id, p.numero, p.estado, p.total_clp, u.nombre,
               p.inicio_retiro_at AS inicio_at, p.limite_retiro_at, p.cierre_at,
               pub.fin_at, count(*) AS cantidad
        FROM salvabolsa.detalles_pedido d
        JOIN salvabolsa.pedidos p ON p.id=d.pedido_id
        JOIN salvabolsa.usuarios u ON u.id=p.vecino_id
        JOIN salvabolsa.publicaciones pub ON pub.id=d.publicacion_id
        WHERE d.publicacion_id=ANY(%s) AND d.quitado_at IS NULL
          AND p.estado='CONFIRMADO' AND p.comercio_id=%s AND pub.comercio_id=%s
        GROUP BY d.publicacion_id, p.id, u.id, pub.id ORDER BY p.numero, p.id
    """, (ids, comercio, comercio)).fetchall()
    for fila in filas:
        resultado[fila["publicacion_id"]].append(dict(
            pedidoId=fila["id"], numeroPedido=fila["numero"], vecinoNombre=nombre_abreviado(fila["nombre"]),
            cantidadBolsas=fila["cantidad"], total=fila["total_clp"], estado=ESTADO_API[fila["estado"]],
            ventana=ventana_publicacion(fila)))
    return resultado


def obtener(conn, comercio, publicacion_id):
    fila = conn.execute("""
        SELECT p.*, c.nombre AS categoria, conteos.* FROM salvabolsa.publicaciones p
        JOIN salvabolsa.categorias c ON c.id=p.categoria_id
        CROSS JOIN LATERAL (""" + CONTEOS_SQL + """) conteos WHERE p.id=%s
    """, (publicacion_id,)).fetchone()
    comprobar_propiedad(fila, comercio, "la publicación")
    pedidos = pedidos_confirmados(conn, [publicacion_id], comercio)
    return presentar(fila, reloj.ahora(conn), pedidos[publicacion_id])


def listar(conn, comercio, consulta):
    instante = reloj.ahora(conn)
    filas = conn.execute("""
        WITH filtradas AS (
            SELECT * FROM salvabolsa.publicaciones WHERE comercio_id=%s AND fecha_local=%s
        ), pagina AS (
            SELECT * FROM filtradas ORDER BY creada_at DESC, id LIMIT %s OFFSET %s
        )
        SELECT p.*, c.nombre AS categoria, conteos.*, totales.total_items
        FROM (SELECT count(*) AS total_items FROM filtradas) totales
        LEFT JOIN pagina p ON true
        LEFT JOIN salvabolsa.categorias c ON c.id=p.categoria_id
        CROSS JOIN LATERAL (""" + CONTEOS_SQL + """) conteos
        ORDER BY p.creada_at DESC, p.id
    """, (comercio, consulta.fecha or instante.date(), consulta.size, consulta.page * consulta.size)).fetchall()
    total = filas[0]["total_items"]
    pagina = [fila for fila in filas if fila["id"] is not None]
    pedidos = pedidos_confirmados(conn, [fila["id"] for fila in pagina], comercio)
    return dict(items=[presentar(fila, instante, pedidos[fila["id"]]) for fila in pagina],
                meta=dict(page=consulta.page, size=consulta.size, totalItems=total,
                          totalPages=(total + consulta.size - 1) // consulta.size))


def despublicar(conn, comercio, publicacion_id, cantidad):
    fila = conn.execute("SELECT comercio_id FROM salvabolsa.publicaciones WHERE id=%s FOR UPDATE", (publicacion_id,)).fetchone()
    comprobar_propiedad(fila, comercio, "la publicación")
    bolsas = conn.execute("""
        SELECT id FROM salvabolsa.bolsas WHERE publicacion_id=%s AND estado='DISPONIBLE'
        ORDER BY id LIMIT %s FOR UPDATE SKIP LOCKED
    """, (publicacion_id, cantidad)).fetchall()
    if not bolsas:
        raise ErrorAPI(409, "TRANSICION_NO_PERMITIDA", "No hay bolsas disponibles para despublicar",
                       [{"campo": "cantidad", "motivo": "0 bolsas en estado DISPONIBLE", "valor": str(cantidad)}])
    local = conn.execute("SELECT usuario_id FROM salvabolsa.comercios WHERE id=%s", (comercio,)).fetchone()
    conn.execute("UPDATE salvabolsa.bolsas SET estado='DESPUBLICADA' WHERE id=ANY(%s)", ([b["id"] for b in bolsas],))
    for bolsa in bolsas:
        auditoria.registrar(conn, actor_tipo="COMERCIO", actor_usuario_id=local["usuario_id"],
                            accion="DESPUBLICAR_BOLSA", entidad="bolsas", entidad_id=bolsa["id"],
                            antes={"estado": "DISPONIBLE"}, despues={"estado": "DESPUBLICADA"})
    conteos = conn.execute("SELECT conteos.* FROM salvabolsa.publicaciones p CROSS JOIN LATERAL (" +
                          CONTEOS_SQL + ") conteos WHERE p.id=%s", (publicacion_id,)).fetchone()
    return dict(publicacionId=publicacion_id, cantidadSolicitada=cantidad,
                cantidadDespublicada=len(bolsas), conteo=conteo(conteos))
