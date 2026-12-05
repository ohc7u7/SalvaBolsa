"""Persistencia de retiros; las transacciones pertenecen al llamador."""


def comercio(conn, identificador, *, bloquear=False):
    return conn.execute('SELECT * FROM salvabolsa.comercios WHERE id=%s' +
                        (' FOR UPDATE' if bloquear else ''), (identificador,)).fetchone()


def en_curso(conn, comercio_id):
    return conn.execute("""SELECT id FROM salvabolsa.transferencias
        WHERE comercio_id=%s AND estado='EN_TRANSFERENCIA'""", (comercio_id,)).fetchone()


def umbral_vigente(conn, instante):
    fila = conn.execute("""SELECT umbral_transferencia_clp FROM salvabolsa.politicas_negocio
        WHERE vigente_desde <= %s ORDER BY vigente_desde DESC, id LIMIT 1""", (instante,)).fetchone()
    return fila["umbral_transferencia_clp"] if fila else None


def cuenta_activa(conn, comercio_id, *, bloquear=True):
    consulta = '''SELECT * FROM salvabolsa.cuentas_abono
        WHERE comercio_id=%s AND desactivada_at IS NULL'''
    return conn.execute(consulta + (' FOR SHARE' if bloquear else ''), (comercio_id,)).fetchone()


def cuenta(conn, identificador):
    return conn.execute('SELECT * FROM salvabolsa.cuentas_abono WHERE id=%s', (identificador,)).fetchone()


def crear(conn, comercio_id, cuenta_id, monto, clave, instante):
    return conn.execute('''INSERT INTO salvabolsa.transferencias
        (comercio_id,cuenta_abono_id,monto_clp,idempotencia,solicitada_at)
        VALUES (%s,%s,%s,%s,%s) RETURNING *''',
        (comercio_id, cuenta_id, monto, clave, instante)).fetchone()


def crear_operacion(conn, transferencia, proveedor, instante, hasta):
    return conn.execute('''INSERT INTO salvabolsa.operaciones_pasarela
        (tipo,transferencia_id,idempotencia,proveedor,creada_at,proximo_intento_at,reintentar_hasta)
        VALUES ('TRANSFERENCIA',%s,%s,%s,%s,%s,%s) RETURNING *''',
        (transferencia['id'], transferencia['idempotencia'], proveedor, instante, instante, hasta)).fetchone()


def obtener(conn, identificador, comercio_id=None, *, bloquear=False):
    query = 'SELECT * FROM salvabolsa.transferencias WHERE id=%s'
    parametros = (identificador,)
    if comercio_id is not None:
        query += ' AND comercio_id=%s'
        parametros += (comercio_id,)
    return conn.execute(query + (' FOR UPDATE' if bloquear else ''), parametros).fetchone()


def operacion(conn, identificador, *, bloquear=False):
    return conn.execute('SELECT * FROM salvabolsa.operaciones_pasarela WHERE transferencia_id=%s' +
                        (' FOR UPDATE' if bloquear else ''), (identificador,)).fetchone()


def listar(conn, comercio_id, page, size):
    total = conn.execute('SELECT count(*) AS n FROM salvabolsa.transferencias WHERE comercio_id=%s',
                         (comercio_id,)).fetchone()['n']
    filas = conn.execute('''SELECT * FROM salvabolsa.transferencias WHERE comercio_id=%s
        ORDER BY solicitada_at DESC,id DESC LIMIT %s OFFSET %s''', (comercio_id, size, page * size)).fetchall()
    return filas, total


def intentos(conn, operacion_id):
    return conn.execute('''SELECT * FROM salvabolsa.intentos_pasarela
        WHERE operacion_id=%s ORDER BY numero''', (operacion_id,)).fetchall()


def cambiar_transferencia(conn, identificador, estado, instante):
    conn.execute('''UPDATE salvabolsa.transferencias SET estado=%s,
        confirmada_at=CASE WHEN %s='TRANSFERIDO' THEN %s ELSE confirmada_at END WHERE id=%s''',
        (estado, estado, instante, identificador))


def cambiar_operacion(conn, identificador, estado, proximo):
    conn.execute('UPDATE salvabolsa.operaciones_pasarela SET estado=%s,proximo_intento_at=%s WHERE id=%s',
                 (estado, proximo, identificador))


def notificar(conn, transferencia, estado, instante):
    return conn.execute('''INSERT INTO salvabolsa.notificaciones
        (usuario_id,transferencia_id,tipo,deduplicacion,programada_at)
        SELECT usuario_id,%s,%s,%s,%s FROM salvabolsa.comercios WHERE id=%s
        ON CONFLICT (deduplicacion) DO NOTHING RETURNING id''',
        (transferencia['id'], estado, f"transferencia:{transferencia['id']}:{estado}",
         instante, transferencia['comercio_id'])).fetchone()


def reservar_intento(conn, operacion_id, instante, proximo):
    conn.execute('UPDATE salvabolsa.operaciones_pasarela SET proximo_intento_at=%s WHERE id=%s',
                 (proximo, operacion_id))
    return conn.execute('''INSERT INTO salvabolsa.intentos_pasarela(operacion_id,numero,iniciado_at)
        SELECT %s,coalesce(max(numero),0)+1,%s FROM salvabolsa.intentos_pasarela
        WHERE operacion_id=%s RETURNING id''', (operacion_id, instante, operacion_id)).fetchone()['id']


def terminar_intento(conn, intento_id, resultado, instante):
    return conn.execute('''UPDATE salvabolsa.intentos_pasarela SET resultado=%s,terminado_at=%s
        WHERE id=%s AND resultado='EN_CURSO' RETURNING id''', (resultado, instante, intento_id)).fetchone()


def guardar_referencia(conn, operacion_id, referencia):
    conn.execute('UPDATE salvabolsa.operaciones_pasarela SET referencia_externa=%s WHERE id=%s',
                 (referencia, operacion_id))


def eventos(conn, operacion_id):
    return conn.execute('SELECT count(*) AS n FROM salvabolsa.eventos_pasarela WHERE operacion_id=%s',
                         (operacion_id,)).fetchone()['n']


def pendientes(conn, instante, limite):
    return conn.execute('''SELECT transferencia_id FROM salvabolsa.operaciones_pasarela
        WHERE tipo='TRANSFERENCIA' AND estado IN ('PENDIENTE','REINTENTANDO','ENVIADA')
        AND proximo_intento_at<=%s ORDER BY proximo_intento_at,id LIMIT %s''',
        (instante, limite)).fetchall()
