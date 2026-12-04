"""Libro inmutable: una clave determinista por hecho económico."""
from . import auditoria, idempotencia, reloj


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
