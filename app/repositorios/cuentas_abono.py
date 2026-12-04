"""Persistencia de cuentas de abono; las transacciones pertenecen al llamador."""


def activa(conn, comercio_id):
    return conn.execute('''SELECT * FROM salvabolsa.cuentas_abono
        WHERE comercio_id=%s AND desactivada_at IS NULL FOR UPDATE''', (comercio_id,)).fetchone()


def insertar(conn, identificador, comercio_id, cifrados, kid, ultimos_4):
    return conn.execute('''INSERT INTO salvabolsa.cuentas_abono
        (id,comercio_id,datos_cifrados,clave_version,ultimos_4) VALUES (%s,%s,%s,%s,%s) RETURNING *''',
        (identificador, comercio_id, cifrados, kid, ultimos_4)).fetchone()


def desactivar(conn, identificador):
    conn.execute('UPDATE salvabolsa.cuentas_abono SET desactivada_at=now() WHERE id=%s', (identificador,))


def pedidos_pendientes(conn, comercio_id):
    return conn.execute('''SELECT count(*) AS n FROM salvabolsa.pedidos
        WHERE comercio_id=%s AND estado='CONFIRMADO' ''', (comercio_id,)).fetchone()['n']
