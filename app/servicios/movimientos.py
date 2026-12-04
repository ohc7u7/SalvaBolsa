"""Libro inmutable: una clave determinista por hecho económico."""
from . import auditoria, idempotencia, reloj


def liquidar_retiro(conn, pedido, instante):
    """Liquidar una sola vez bajo el bloqueo del pedido, sin confirmar la transacción."""
    pago = conn.execute('SELECT id FROM salvabolsa.pagos WHERE pedido_id=%s AND aplicado',
                        (pedido['id'],)).fetchone()
    if pago is None:
        from app.nucleo.errores import ErrorAPI
        raise ErrorAPI(409, 'TRANSICION_NO_PERMITIDA', 'El pedido no tiene un pago aplicado.')
    total = pedido['total_clp']
    liquidacion = conn.execute("""INSERT INTO salvabolsa.liquidaciones
        (pedido_id,pago_id,tipo,total_clp,comercio_clp,vecino_clp,reembolso_pct,creada_at)
        VALUES (%s,%s,'RETIRO',%s,%s,0,0,%s) RETURNING id""",
        (pedido['id'], pago['id'], total, total, instante)).fetchone()
    auditoria.registrar(conn, actor_tipo='COMERCIO', accion='LIQUIDAR_RETIRO',
        entidad='liquidaciones', entidad_id=liquidacion['id'], monto_clp=total,
        despues={'tipo': 'RETIRO', 'comercioClp': total, 'vecinoClp': 0})
    registrar(conn, hecho=f"retiro:{pedido['id']}", comercio_id=pedido['comercio_id'],
        monto=total, origen='EN_CUSTODIA', destino='DISPONIBLE', pago_id=pago['id'],
        liquidacion_id=liquidacion['id'], actor_tipo='COMERCIO')


def compensar_no_retiro(conn, pedido, pago_id, liquidacion_id, monto):
    if monto > 0:
        return registrar(conn, hecho=f"no-retiro:{pedido['id']}", comercio_id=pedido['comercio_id'],
            monto=monto, origen='EN_CUSTODIA', destino='DISPONIBLE', pago_id=pago_id,
            liquidacion_id=liquidacion_id, actor_tipo='SISTEMA')


def registrar(conn, *, hecho, comercio_id, monto, origen, destino, pago_id=None,
              liquidacion_id=None, reembolso_id=None, transferencia_id=None, actor_tipo='PASARELA'):
    if type(monto) is not int or monto <= 0:
        raise ValueError('El monto debe ser un entero positivo.')
    clave = idempotencia.clave_por_hecho(f'movimiento:{hecho}')
    fila = conn.execute("""INSERT INTO salvabolsa.movimientos_financieros
        (comercio_id,pago_id,liquidacion_id,reembolso_id,transferencia_id,monto_clp,
         origen,destino,idempotencia,creado_at)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT (idempotencia) DO NOTHING RETURNING *""",
        (comercio_id, pago_id, liquidacion_id, reembolso_id, transferencia_id,
         monto, origen, destino, clave, reloj.ahora(conn))).fetchone()
    if fila:
        auditoria.registrar(conn, actor_tipo=actor_tipo, accion='REGISTRAR_MOVIMIENTO',
            entidad='movimientos_financieros', entidad_id=fila['id'], monto_clp=monto,
            despues={'origen': origen, 'destino': destino})
    return fila


def saldo_disponible(conn, comercio_id):
    fila = conn.execute("""SELECT coalesce(sum(
        CASE WHEN destino='DISPONIBLE' THEN monto_clp ELSE 0 END -
        CASE WHEN origen='DISPONIBLE' THEN monto_clp ELSE 0 END),0) AS saldo
        FROM salvabolsa.movimientos_financieros WHERE comercio_id=%s""",
        (comercio_id,)).fetchone()
    return int(fila['saldo'])
