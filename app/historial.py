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
            SELECT p.* FROM salvabolsa.pedidos p WHERE vecino_id=%s AND estado=ANY(%s)
        ), pagina AS (
            SELECT * FROM propios ORDER BY creado_at DESC, id DESC LIMIT %s OFFSET %s
        )
        SELECT pagina.*, cuenta.total
        FROM (SELECT count(*) AS total FROM propios) cuenta LEFT JOIN pagina ON true
        ORDER BY pagina.creado_at DESC, pagina.id DESC
    """, (*filtro, tamano, pagina * tamano)).fetchall()
    return [fila for fila in filas if fila["id"] is not None], filas[0]["total"]
