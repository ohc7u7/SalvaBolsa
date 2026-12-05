import logging
from datetime import timedelta

from ..esquemas.categorias import CODIGO_POR_CATEGORIA
from ..nucleo.conexion import conexion, lectura_consistente
from ..nucleo.errores import ErrorAPI
from ..repositorios import pedidos as repositorio


ESTADOS = {
    "RESERVADA": "EN_CARRITO",
    "CONFIRMADA": "CONFIRMADO",
    "RETIRADA": "RETIRADO",
    "EXPIRADA_NO_SHOW": "NO_RETIRADO",
    "ANULADA": "ANULADO",
    "CANCELADA_REEMBOLSADA": "CANCELADO_REEMBOLSO",
}

ACTIVOS = {"RESERVADA", "CONFIRMADA"}
GRUPOS = {
    "ACTIVOS": ACTIVOS,
    "HISTORIAL": ESTADOS.keys() - ACTIVOS,
    "TODOS": set(ESTADOS),
}


ESTADO_API = {interno: externo for externo, interno in ESTADOS.items()}
INSIGNIAS = {
    "RESERVADA": "En carrito", "CONFIRMADA": "Pagado · Pendiente de retiro",
    "RETIRADA": "Retirado", "EXPIRADA_NO_SHOW": "No retirado",
    "ANULADA": "Anulado", "CANCELADA_REEMBOLSADA": "Cancelado · Reembolsado",
}


def sin_representacion():
    return ErrorAPI(500, "ERROR_INTERNO", "No fue posible representar los datos de este pedido.")


def item_pedido(d, estado):
    estados = {"RETENIDA": "RESERVADA", "ADJUDICADA": "RESERVADA", "RETIRADA": "RETIRADA",
               "NO_RETIRADA": "EXPIRADA"}
    if d["reserva_estado"] in {"LIBERADA", "VENCIDA"} and estado in {"ANULADA", "CANCELADA_REEMBOLSADA"}:
        liberada_at = d["cerrada_at"] or d["quitado_at"]
        if liberada_at is None:
            raise sin_representacion()
        estados[d["reserva_estado"]] = "EXPIRADA" if liberada_at >= d["fin_at"] else "DISPONIBLE"
    if d["reserva_estado"] not in estados:
        raise sin_representacion()
    item = dict(itemId=d["id"], bolsaId=d["bolsa_id"], publicacionId=d["publicacion_id"],
                nombre=d["nombre"], categoria=CODIGO_POR_CATEGORIA[d["categoria"]],
                precioRemate=d["precio_clp"], valorMinimoGarantizado=d["valor_minimo_clp"],
                estadoBolsa=estados[d["reserva_estado"]])
    if estado == "RESERVADA":
        item["retencionExpiraEn"] = d["vence_at"]
    return item


def reembolso_api(r):
    motivos = {"PAGO_TARDIO": "PAGO_TARDIO_100", "NO_RETIRO": "NO_RETIRO_30",
               "COBRO_DUPLICADO": "COBRO_DUPLICADO_100"}
    estados = {"PENDIENTE": "SOLICITADO", "ENVIADO": "SOLICITADO", "REINTENTANDO": "REINTENTANDO",
               "CONFIRMADO": "COMPLETADO", "FALLIDO": "FALLIDO"}
    if r["motivo"] not in motivos or r["intentos"] < 0:
        raise sin_representacion()
    datos = dict(reembolsoId=str(r["id"]), motivo=motivos[r["motivo"]], monto=r["monto_clp"],
                 estado=estados[r["estado"]], medio="MEDIO_PAGO_ORIGINAL",
                 solicitadoEn=r["creado_at"], intentos=r["intentos"])
    if r["confirmado_at"] is not None:
        datos["completadoEn"] = r["confirmado_at"]
    return datos


def presentar_pedido(p, detalles, pagos, devoluciones):
    estado = ESTADO_API[p["estado"]]
    activos = [d for d in detalles if d["quitado_at"] is None]
    if estado == "ANULADA" and not activos:
        activos = sorted(detalles, key=lambda d: (d["quitado_at"], d["id"]), reverse=True)[:3]
    if estado == "CONFIRMADA":
        activos = [d for d in activos if d["reserva_estado"] != "LIBERADA"]
    # Cuando ya no quedan bolsas, los detalles históricos conservan la ventana.
    horarios = activos or detalles
    if not horarios:
        raise sin_representacion()
    inicio = max(d.get("inicio_at", p["inicio_retiro_at"]) for d in horarios)
    fin = min(d["fin_at"] for d in horarios)
    limite = min(fin + timedelta(minutes=15), p["limite_retiro_at"], p["cierre_at"])
    if fin <= inicio:
        fin = limite
    datos = dict(pedidoId=p["id"], numeroPedido=p["numero"], estado=estado, insignia=INSIGNIAS[estado],
                 comercio=dict(comercioId=p["comercio_id"], nombreComercial=p["nombre_comercio"],
                               direccion=p["direccion_retiro_snapshot"],
                               comuna={"Temuco": "TEMUCO", "Padre Las Casas": "PADRE_LAS_CASAS"}[p["comuna"]]),
                 items=[item_pedido(d, estado) for d in activos], total=p["total_clp"],
                 ventana=dict(inicio=inicio, fin=fin, limiteRetiro=limite,
                              corteCierre=p["cierre_at"]),
                 credencialDisponible=estado == "CONFIRMADA", reembolsos=[reembolso_api(r) for r in devoluciones],
                 creadoEn=p["creado_at"], actualizadoEn=p["actualizado_at"])
    if estado == "RESERVADA":
        datos["retencionExpiraEn"] = p["vence_retencion_at"]
    if len(pagos) == 1 or any(pg["aplicado"] for pg in pagos):
        pg = next((pg for pg in pagos if pg["aplicado"]), pagos[0])
        pago = dict(estado="PENDIENTE" if pg["estado"] == "CREADO" else pg["estado"],
                    pagoTardio=bool(pg["aprobado_at"] and pg["aprobado_at"] > p["vence_retencion_at"]))
        for nombre, campo in [("sesionPagoId","sesion_externa_id"), ("transaccionId","transaccion_externa_id"),
                              ("pagadoEn","aprobado_at")]:
            if pg[campo] is not None:
                pago[nombre] = pg[campo]
        datos["pago"] = pago
    for r, reembolso in zip(devoluciones, datos["reembolsos"]):
        if r["motivo"] == "NO_RETIRO":
            pct = r["reembolso_pct"]
            if pct != int(pct):
                raise sin_representacion()
            datos["liquidacion"] = dict(pedidoId=p["id"], numeroPedido=p["numero"], montoTotal=r["total_liquidado"],
                                        porcentajeComercio=100-int(pct), porcentajeReembolso=int(pct),
                                        compensacionComercio=r["comercio_clp"], reembolsoVecino=r["vecino_clp"],
                                        corteCierre=p["cierre_at"], liquidadoEn=r["liquidado_en"],
                                        estadoReembolso=reembolso["estado"])
    return datos


def metricas(usuario):
    with conexion() as conn:
        return repositorio.metricas(conn, usuario)


def pagina_de_pedidos(conn, vecino, grupo, estados, pagina, tamano):
    seleccion = GRUPOS[grupo]
    if estados:
        seleccion = seleccion.intersection(estados)
    return repositorio.pagina(conn, vecino, [ESTADOS[estado] for estado in seleccion], pagina, tamano)


def pedidos_visibles(conn, usuario, grupo, estados):
    # Cuenta y pagina solo pedidos representables en la misma lectura consistente.
    lote = 100
    pagina = 0
    while True:
        filas, total = pagina_de_pedidos(conn, usuario, grupo, estados, pagina, lote)
        ids = [fila["id"] for fila in filas]
        detalles, pagos, devoluciones = repositorio.movimientos_de_pagina(conn, usuario, ids)
        for fila in filas:
            pedido_id = fila["id"]
            try:
                pedido = presentar_pedido(fila, detalles.get(pedido_id, []), pagos.get(pedido_id, []),
                                          devoluciones.get(pedido_id, []))
            except (ErrorAPI, KeyError, ValueError, TypeError, ArithmeticError):
                logging.getLogger(__name__).warning("Datos de pedido incompatibles con el historial: %s", pedido_id)
                continue
            yield pedido
        pagina += 1
        if pagina * lote >= total:
            break


def pedidos(usuario, grupo, estado, page, size):
    inicio = page * size
    total = 0
    items = []
    with lectura_consistente() as conn:
        for pedido in pedidos_visibles(conn, usuario, grupo, estado or []):
            if inicio <= total < inicio + size:
                items.append(pedido)
            total += 1
    return {"items": items, "meta": {"page": page, "size": size, "totalItems": total,
                                     "totalPages": (total + size - 1) // size}}
