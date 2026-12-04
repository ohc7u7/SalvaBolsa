from ..repositorios.pedidos import movimientos_de_pagina
from ..nucleo.errores import ErrorAPI
from .compras_pagos import presentar_pedido


def obtener_pedido(conn, vecino, pedido_id):
    """Lee un pedido y sus movimientos dentro de la instantánea del llamador."""
    fila = conn.execute("""
        SELECT p.*, c.nombre AS nombre_comercio, c.comuna, 1::bigint AS total
        FROM salvabolsa.pedidos p JOIN salvabolsa.comercios c ON c.id=p.comercio_id
        WHERE p.id=%s
    """, (pedido_id,)).fetchone()
    if fila is None:
        raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "El pedido no existe.")
    if fila["vecino_id"] != vecino:
        raise ErrorAPI(403, "RECURSO_AJENO", "El pedido pertenece a otro vecino.")
    detalles, pagos, devoluciones = movimientos_de_pagina(conn, vecino, [pedido_id])
    return presentar_pedido(fila, detalles.get(pedido_id, []), pagos.get(pedido_id, []),
                            devoluciones.get(pedido_id, []))
