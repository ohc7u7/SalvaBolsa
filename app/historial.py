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


def pagina_de_pedidos(conn, vecino, grupo, estados, pagina, tamano):
    seleccion = GRUPOS[grupo]
    if estados:
        seleccion = seleccion.intersection(estados)
    filtro = (vecino, [ESTADOS[estado] for estado in seleccion])
    # La cuenta y la página comparten una sola lectura, incluso si la página está vacía.
    filas = conn.execute("""
        WITH propios AS (
            SELECT p.*, c.nombre AS nombre_comercio, c.comuna
            FROM salvabolsa.pedidos p JOIN salvabolsa.comercios c ON c.id=p.comercio_id
            WHERE p.vecino_id=%s AND p.estado=ANY(%s)
              AND (p.estado NOT IN ('ANULADO','EN_CARRITO') OR EXISTS (
                  SELECT 1 FROM salvabolsa.detalles_pedido d WHERE d.pedido_id=p.id
                    AND (p.estado='ANULADO' OR d.quitado_at IS NULL)
              ))
        ), pagina AS (
            SELECT * FROM propios ORDER BY creado_at DESC, id DESC LIMIT %s OFFSET %s
        )
        SELECT pagina.*, cuenta.total
        FROM (SELECT count(*) AS total FROM propios) cuenta LEFT JOIN pagina ON true
        ORDER BY pagina.creado_at DESC, pagina.id DESC
    """, (*filtro, tamano, pagina * tamano)).fetchall()
    return [fila for fila in filas if fila["id"] is not None], filas[0]["total"]


def por_pedido(filas):
    resultado = {}
    for fila in filas:
        resultado.setdefault(fila["pedido_id"], []).append(fila)
    return resultado


def movimientos_de_pagina(conn, vecino, ids):
    """Carga las colecciones por separado para que bolsas y pagos no multipliquen las filas."""
    if not ids:
        return {}, {}, {}
    filtro = (vecino, ids)
    detalles = conn.execute("""
        SELECT d.*, pub.nombre, pub.fin_at, cat.nombre AS categoria, r.bolsa_id,
               r.estado AS reserva_estado, r.vence_at, r.cerrada_at
        FROM salvabolsa.pedidos p JOIN salvabolsa.detalles_pedido d ON d.pedido_id=p.id
        JOIN salvabolsa.publicaciones pub ON pub.id=d.publicacion_id
        JOIN salvabolsa.categorias cat ON cat.id=pub.categoria_id
        LEFT JOIN LATERAL (
            SELECT bolsa_id, estado, vence_at, cerrada_at FROM salvabolsa.reservas
            WHERE detalle_id=d.id ORDER BY retenida_at DESC, id DESC LIMIT 1
        ) r ON true
        WHERE p.vecino_id=%s AND p.id=ANY(%s)
        ORDER BY d.pedido_id, d.agregado_at, d.id
    """, filtro).fetchall()
    pagos = conn.execute("""
        SELECT pg.* FROM salvabolsa.pedidos p JOIN salvabolsa.pagos pg ON pg.pedido_id=p.id
        WHERE p.vecino_id=%s AND p.id=ANY(%s) ORDER BY pg.pedido_id, pg.creado_at DESC, pg.id
    """, filtro).fetchall()
    devoluciones = conn.execute("""
        SELECT p.id AS pedido_id, r.*, l.comercio_clp, l.vecino_clp, l.reembolso_pct,
               l.total_clp AS total_liquidado, l.creada_at AS liquidado_en,
               (SELECT count(*) FROM salvabolsa.intentos_pasarela i
                JOIN salvabolsa.operaciones_pasarela o ON o.id=i.operacion_id
                WHERE o.reembolso_id=r.id) AS intentos
        FROM salvabolsa.pedidos p JOIN salvabolsa.pagos pg ON pg.pedido_id=p.id
        JOIN salvabolsa.reembolsos r ON r.pago_id=pg.id
        LEFT JOIN salvabolsa.liquidaciones l ON l.id=r.liquidacion_id
        WHERE p.vecino_id=%s AND p.id=ANY(%s) ORDER BY p.id, r.creado_at, r.id
    """, filtro).fetchall()
    return por_pedido(detalles), por_pedido(pagos), por_pedido(devoluciones)
