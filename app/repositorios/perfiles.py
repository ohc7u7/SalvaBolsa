def consultar(conn, usuario):
    return conn.execute("""
        SELECT u.id AS "usuarioId", u.nombre, u.email, u.telefono, u.estado,
               v.comuna, v.barrio, r.minutos,
               ARRAY(SELECT c.canal FROM salvabolsa.preferencias_canal c
                     WHERE c.usuario_id=u.id AND c.habilitado ORDER BY c.canal) AS canales,
               (SELECT t.email_destino FROM salvabolsa.tokens_cuenta t
                WHERE t.usuario_id=u.id AND t.proposito='CAMBIAR_EMAIL'
                  AND t.consumido_at IS NULL AND t.expira_at > now()
                ORDER BY t.creado_at DESC, t.id LIMIT 1) AS "emailPendienteVerificacion"
          FROM salvabolsa.vecinos v JOIN salvabolsa.usuarios u ON u.id=v.id
          JOIN salvabolsa.opciones_recordatorio r ON r.id=v.recordatorio_id
         WHERE u.id=%s AND u.estado <> 'ELIMINADA'
    """, (usuario,)).fetchone()


def bloquear_cuenta(conn, usuario):
    return conn.execute("""
        SELECT u.email FROM salvabolsa.usuarios u JOIN salvabolsa.vecinos v ON v.id=u.id
        WHERE u.id=%s AND u.estado <> 'ELIMINADA' FOR UPDATE OF u
    """, (usuario,)).fetchone()


def actualizar_contacto(conn, usuario, nombre, telefono):
    conn.execute("""
        UPDATE salvabolsa.usuarios SET nombre=COALESCE(%s,nombre), telefono=COALESCE(%s,telefono)
        WHERE id=%s
    """, (nombre, telefono, usuario))


def actualizar_ubicacion(conn, usuario, comuna, barrio):
    conn.execute("""
        UPDATE salvabolsa.vecinos SET comuna=COALESCE(%s,comuna), barrio=COALESCE(%s,barrio)
        WHERE id=%s
    """, (comuna, barrio, usuario))


def recordatorio_activo(conn, minutos):
    return conn.execute("""
        SELECT id FROM salvabolsa.opciones_recordatorio WHERE minutos=%s AND activa FOR SHARE
    """, (minutos,)).fetchone()


def elegir_recordatorio(conn, usuario, recordatorio_id):
    conn.execute("UPDATE salvabolsa.vecinos SET recordatorio_id=%s WHERE id=%s", (recordatorio_id, usuario))


def desactivar_canales(conn, usuario):
    conn.execute("UPDATE salvabolsa.preferencias_canal SET habilitado=false WHERE usuario_id=%s", (usuario,))


def activar_canal(conn, usuario, canal):
    conn.execute("""
        INSERT INTO salvabolsa.preferencias_canal(usuario_id,canal,habilitado) VALUES (%s,%s,true)
        ON CONFLICT (usuario_id,canal) DO UPDATE SET habilitado=true
    """, (usuario, canal))


def cuenta_por_correo(conn, correo):
    return conn.execute("SELECT id FROM salvabolsa.usuarios WHERE email=%s", (correo,)).fetchone()


def correo_pendiente(conn, usuario):
    return conn.execute("""
        SELECT email_destino FROM salvabolsa.tokens_cuenta
        WHERE usuario_id=%s AND proposito='CAMBIAR_EMAIL' AND consumido_at IS NULL AND expira_at > now()
        ORDER BY creado_at DESC, id LIMIT 1
    """, (usuario,)).fetchone()
