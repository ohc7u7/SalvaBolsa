"""Transiciones dentro de la transacción del llamador.

El llamador bloquea primero al vecino, luego todos los pedidos por id y,
antes de liberar varios pedidos, sus bolsas por id mediante bloquear_bolsas.
No se hace commit aquí: la auditoría es parte de la misma transacción.
"""
from app.nucleo.errores import ErrorAPI
from . import auditoria


def retirar_pedido(conn, pedido, instante):
    """Requiere vecino y pedido bloqueados; bloquea las bolsas por id."""
    detalles = conn.execute("""SELECT r.id AS reserva_id, r.estado AS reserva_estado,
        b.id AS bolsa_id, b.estado AS bolsa_estado
        FROM salvabolsa.detalles_pedido d JOIN salvabolsa.reservas r ON r.detalle_id=d.id
        JOIN salvabolsa.bolsas b ON b.id=r.bolsa_id
        WHERE d.pedido_id=%s AND d.quitado_at IS NULL AND r.estado='ADJUDICADA'
        ORDER BY b.id FOR UPDATE OF b""", (pedido['id'],)).fetchall()
    for d in detalles:
        conn.execute("UPDATE salvabolsa.reservas SET estado='RETIRADA', cerrada_at=%s WHERE id=%s",
                     (instante, d['reserva_id']))
        auditar(conn, 'reservas', d['reserva_id'], d['reserva_estado'], 'RETIRADA', actor_tipo='COMERCIO')
        conn.execute("UPDATE salvabolsa.bolsas SET estado='RETIRADA' WHERE id=%s", (d['bolsa_id'],))
        auditar(conn, 'bolsas', d['bolsa_id'], d['bolsa_estado'], 'RETIRADA', actor_tipo='COMERCIO')
    cambiar_pedido(conn, pedido, instante, 'RETIRADO', actor_tipo='COMERCIO')


def no_retirar_pedido(conn, pedido, instante):
    """Requiere vecino y pedido bloqueados; nunca omite bolsas del pedido."""
    detalles = conn.execute("""SELECT r.id AS reserva_id, r.estado AS reserva_estado,
        b.id AS bolsa_id, b.estado AS bolsa_estado
        FROM salvabolsa.detalles_pedido d JOIN salvabolsa.reservas r ON r.detalle_id=d.id
        JOIN salvabolsa.bolsas b ON b.id=r.bolsa_id
        WHERE d.pedido_id=%s AND d.quitado_at IS NULL AND r.estado='ADJUDICADA'
        ORDER BY b.id FOR UPDATE OF b""", (pedido['id'],)).fetchall()
    for detalle in detalles:
        conn.execute("UPDATE salvabolsa.reservas SET estado='NO_RETIRADA', cerrada_at=%s WHERE id=%s",
                     (instante, detalle['reserva_id']))
        auditar(conn, 'reservas', detalle['reserva_id'], detalle['reserva_estado'], 'NO_RETIRADA')
        conn.execute("UPDATE salvabolsa.bolsas SET estado='EXPIRADA' WHERE id=%s", (detalle['bolsa_id'],))
        auditar(conn, 'bolsas', detalle['bolsa_id'], detalle['bolsa_estado'], 'EXPIRADA')
    cambiar_pedido(conn, pedido, instante, 'NO_RETIRADO')


def auditar(conn, entidad, identificador, anterior, nuevo, vecino=None, actor_tipo=None):
    auditoria.registrar(conn, actor_tipo=actor_tipo or ('VECINO' if vecino else 'SISTEMA'),
                        actor_usuario_id=vecino, accion='CAMBIAR_ESTADO', entidad=entidad,
                        entidad_id=identificador, antes={'estado': anterior}, despues={'estado': nuevo})


def cambiar_pedido(conn, pedido, instante, estado, *, vecino=None, actor_tipo=None):
    """Requiere el pedido bloqueado; también audita cambios que conservan estado."""
    conn.execute('UPDATE salvabolsa.pedidos SET estado=%s, actualizado_at=%s WHERE id=%s',
                 (estado, instante, pedido['id']))
    auditar(conn, 'pedidos', pedido['id'], pedido['estado'], estado, vecino, actor_tipo)


def comprobar_sin_pago(conn, pedido):
    if conn.execute("SELECT id FROM salvabolsa.pagos WHERE pedido_id=%s AND estado='APROBADO' LIMIT 1",
                    (pedido['id'],)).fetchone():
        raise ErrorAPI(409, 'TRANSICION_NO_PERMITIDA', 'El pedido ya fue pagado y no puede cancelarse',
                       [{'campo': 'pedidoId', 'motivo': 'Estado actual CONFIRMADA', 'valor': str(pedido['id'])}])


def bloquear_bolsas(conn, pedidos):
    """Bloquea en orden global las bolsas activas de los pedidos ya bloqueados."""
    if pedidos:
        conn.execute("""
            SELECT b.id FROM salvabolsa.bolsas b
            JOIN salvabolsa.reservas r ON r.bolsa_id=b.id
            JOIN salvabolsa.detalles_pedido d ON d.id=r.detalle_id
            WHERE d.pedido_id=ANY(%s) AND d.quitado_at IS NULL AND r.estado='RETENIDA'
            ORDER BY b.id FOR UPDATE OF b
        """, ([p['id'] for p in pedidos],)).fetchall()


def liberar_detalle(conn, detalle, instante, *, vencido=False, vecino=None, actor_tipo=None):
    """Requiere pedido y bolsa bloqueados. No cambia quitado_at."""
    reserva_estado = 'VENCIDA' if vencido else 'LIBERADA'
    bolsa_estado = 'DISPONIBLE' if instante < detalle['fin_at'] else 'EXPIRADA'
    conn.execute('UPDATE salvabolsa.reservas SET estado=%s, cerrada_at=%s WHERE id=%s',
                 (reserva_estado, instante, detalle['reserva_id']))
    auditar(conn, 'reservas', detalle['reserva_id'], detalle['reserva_estado'], reserva_estado, vecino, actor_tipo)
    conn.execute('UPDATE salvabolsa.bolsas SET estado=%s WHERE id=%s', (bolsa_estado, detalle['bolsa_id']))
    auditar(conn, 'bolsas', detalle['bolsa_id'], detalle['bolsa_estado'], bolsa_estado, vecino, actor_tipo)
    return bolsa_estado


def liberar_pedido(conn, pedido, instante, vencido, *, actor_tipo=None):
    """Libera un EN_CARRITO ya bloqueado; conserva sus detalles históricos.

    Devuelve conteos de pedidos, reservas y bolsas disponibles/expiradas.
    Para varios pedidos, bloquear_bolsas debe llamarse sobre el conjunto primero.
    """
    if pedido['estado'] != 'EN_CARRITO':
        raise ErrorAPI(409, 'TRANSICION_NO_PERMITIDA', 'El pedido no está en carrito.')
    comprobar_sin_pago(conn, pedido)
    detalles = conn.execute("""
        SELECT r.id AS reserva_id, r.estado AS reserva_estado, b.id AS bolsa_id,
               b.estado AS bolsa_estado, pub.fin_at
        FROM salvabolsa.detalles_pedido d
        JOIN salvabolsa.reservas r ON r.detalle_id=d.id
        JOIN salvabolsa.bolsas b ON b.id=r.bolsa_id
        JOIN salvabolsa.publicaciones pub ON pub.id=d.publicacion_id
        WHERE d.pedido_id=%s AND d.quitado_at IS NULL AND r.estado='RETENIDA'
        ORDER BY b.id FOR UPDATE OF b
    """, (pedido['id'],)).fetchall()
    conteos = dict(pedidos=1, reservas=len(detalles), disponibles=0, expiradas=0)
    vecino = None if vencido else pedido['vecino_id']
    for detalle in detalles:
        estado = liberar_detalle(conn, detalle, instante, vencido=vencido, vecino=vecino, actor_tipo=actor_tipo)
        conteos['disponibles' if estado == 'DISPONIBLE' else 'expiradas'] += 1
    cambiar_pedido(conn, pedido, instante, 'ANULADO', vecino=vecino, actor_tipo=actor_tipo)
    return conteos
