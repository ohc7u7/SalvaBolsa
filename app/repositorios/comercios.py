def perfil(conn, comercio_id, *, bloquear=False):
    consulta = """SELECT c.*, u.estado
        FROM salvabolsa.comercios c JOIN salvabolsa.usuarios u ON u.id=c.usuario_id
        WHERE c.id=%s AND u.estado<>'ELIMINADA'"""
    if bloquear:
        consulta += " FOR UPDATE OF c"
    return conn.execute(consulta, (comercio_id,)).fetchone()


def actualizar(conn, comercio_id, perfil):
    conn.execute("""UPDATE salvabolsa.comercios
        SET nombre=%(nombre)s, direccion=%(direccion)s, comuna=%(comuna)s, telefono=%(telefono)s,
            latitud=%(latitud)s, longitud=%(longitud)s, cierre_habitual=%(cierre_habitual)s,
            retiro_inicio_habitual=%(retiro_inicio_habitual)s, retiro_fin_habitual=%(retiro_fin_habitual)s
        WHERE id=%(id)s""", perfil | {"id": comercio_id})
