def saldo(conn, comercio_id):
    return conn.execute("""SELECT
        (SELECT coalesce(sum(total_clp), 0) FROM salvabolsa.pedidos
         WHERE comercio_id=%(comercio)s AND estado='CONFIRMADO') AS custodia,
        coalesce(sum(monto_clp) FILTER (WHERE estado='EN_TRANSFERENCIA'), 0) AS en_transferencia,
        coalesce(sum(monto_clp) FILTER (WHERE estado='TRANSFERIDO'), 0) AS transferido
        FROM salvabolsa.transferencias WHERE comercio_id=%(comercio)s""",
        {"comercio": comercio_id}).fetchone()


def bolsas_vendidas(conn, comercio_id, inicio, fin):
    return conn.execute("""SELECT count(*) AS cantidad
        FROM salvabolsa.pagos pg JOIN salvabolsa.pedidos p ON p.id=pg.pedido_id
        JOIN salvabolsa.detalles_pedido d ON d.pedido_id=p.id AND d.quitado_at IS NULL
        WHERE p.comercio_id=%s AND p.estado IN ('CONFIRMADO','RETIRADO','NO_RETIRADO')
          AND pg.aplicado AND pg.aprobado_at >= %s AND pg.aprobado_at < %s""",
        (comercio_id, inicio, fin)).fetchone()["cantidad"]


def liquidaciones(conn, comercio_id, inicio, fin):
    return conn.execute("""SELECT l.tipo, count(*) AS cantidad, sum(l.total_clp) AS total,
               sum(coalesce(m.monto_clp, 0)) AS liberado, sum(detalles.cantidad) AS bolsas
        FROM salvabolsa.liquidaciones l
        JOIN salvabolsa.pedidos p ON p.id=l.pedido_id
        LEFT JOIN salvabolsa.movimientos_financieros m ON m.liquidacion_id=l.id
            AND m.origen='EN_CUSTODIA' AND m.destino='DISPONIBLE'
        CROSS JOIN LATERAL (
            SELECT count(*) AS cantidad FROM salvabolsa.detalles_pedido d
            WHERE d.pedido_id=p.id AND d.quitado_at IS NULL
        ) detalles
        WHERE p.comercio_id=%s AND coalesce(m.creado_at,l.creada_at) >= %s
          AND coalesce(m.creado_at,l.creada_at) < %s
        GROUP BY l.tipo""", (comercio_id, inicio, fin)).fetchall()


def pendientes(conn, comercio_id, inicio, fin):
    return conn.execute("""SELECT p.id, p.numero, p.total_clp, u.nombre,
               p.inicio_retiro_at AS inicio_at, p.limite_retiro_at, p.cierre_at,
               detalles.cantidad, detalles.fin_at
        FROM salvabolsa.pedidos p JOIN salvabolsa.usuarios u ON u.id=p.vecino_id
        CROSS JOIN LATERAL (
            SELECT count(*) AS cantidad, min(pub.fin_at) AS fin_at
            FROM salvabolsa.detalles_pedido d
            JOIN salvabolsa.publicaciones pub ON pub.id=d.publicacion_id
            WHERE d.pedido_id=p.id AND d.quitado_at IS NULL
        ) detalles
        WHERE p.comercio_id=%s AND p.estado='CONFIRMADO' AND detalles.cantidad > 0
          AND p.inicio_retiro_at >= %s AND p.inicio_retiro_at < %s
        ORDER BY p.inicio_retiro_at, p.id""", (comercio_id, inicio, fin)).fetchall()


def movimientos(conn, comercio_id, desde, hasta, tipo, page, size):
    filas = conn.execute("""WITH clasificados AS (
        SELECT m.id AS "movimientoId", m.creado_at AS fecha, p.id AS "pedidoId",
               p.numero AS "numeroPedido", m.transferencia_id AS "retiroFondosId",
               CASE WHEN m.origen='DISPONIBLE' THEN -m.monto_clp ELSE m.monto_clp END AS monto,
               CASE WHEN m.origen='DISPONIBLE' AND t.estado='TRANSFERIDO' THEN 'TRANSFERIDO'
                    ELSE m.destino END AS "estadoFondos",
               CASE
                   WHEN m.origen='EXTERNO' AND m.destino='EN_CUSTODIA' AND pg.aplicado
                        AND p.estado IN ('CONFIRMADO','RETIRADO','NO_RETIRADO') THEN 'VENTA'
                   WHEN m.origen='EN_CUSTODIA' AND m.destino='DISPONIBLE' AND l.tipo='RETIRO'
                        THEN 'LIBERACION'
                   WHEN m.origen='EN_CUSTODIA' AND m.destino='DISPONIBLE' AND l.tipo='NO_RETIRO'
                        THEN 'COMPENSACION_NO_RETIRO'
                   WHEN m.origen='DISPONIBLE' AND m.destino='EN_TRANSFERENCIA' THEN 'TRANSFERENCIA'
                   WHEN m.origen='EN_TRANSFERENCIA' AND m.destino='DISPONIBLE'
                        THEN 'REVERSA_TRANSFERENCIA'
               END AS tipo
        FROM salvabolsa.movimientos_financieros m
        LEFT JOIN salvabolsa.pagos pg ON pg.id=m.pago_id
        LEFT JOIN salvabolsa.liquidaciones l ON l.id=m.liquidacion_id
        LEFT JOIN salvabolsa.pedidos p ON p.id=coalesce(pg.pedido_id,l.pedido_id)
        LEFT JOIN salvabolsa.transferencias t ON t.id=m.transferencia_id
        WHERE m.comercio_id=%s
          AND m.creado_at >= coalesce(%s::timestamptz,'-infinity')
          AND m.creado_at < coalesce(%s::timestamptz,'infinity')
    ), filtrados AS (
        SELECT * FROM clasificados WHERE tipo=coalesce(%s,tipo)
    ), pagina AS (
        SELECT * FROM filtrados ORDER BY fecha DESC, "movimientoId" DESC LIMIT %s OFFSET %s
    )
    SELECT pagina.*, cuenta.total
    FROM (SELECT count(*) AS total FROM filtrados) cuenta LEFT JOIN pagina ON true
    ORDER BY pagina.fecha DESC, pagina."movimientoId" DESC
    """, (comercio_id, desde, hasta, tipo, size, page * size)).fetchall()
    total = filas[0]["total"]
    items = [fila for fila in filas if fila["movimientoId"] is not None]
    for fila in items:
        del fila["total"]
    return items, total
