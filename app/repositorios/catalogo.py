CONSULTA_PLANTILLAS = """
        SELECT p.id AS "plantillaId", p.comercio_id, p.nombre, c.nombre AS categoria,
               p.contenido_posible AS "descripcionContenido", p.alergenos,
               p.valor_referencia_clp AS "valorReferencia", p.archivada_at IS NOT NULL AS archivada,
               p.creada_at AS "creadaEn", p.actualizada_at AS "actualizadaEn"
          FROM salvabolsa.plantillas_bolsa p JOIN salvabolsa.categorias c ON c.id=p.categoria_id
"""


def buscar(conn, plantilla_id):
    return conn.execute(CONSULTA_PLANTILLAS + " WHERE p.id=%s", (plantilla_id,)).fetchone()


def insertar(conn, comercio, valores):
    return conn.execute("""
            INSERT INTO salvabolsa.plantillas_bolsa
                (comercio_id, categoria_id, nombre, contenido_posible, alergenos, valor_referencia_clp)
            VALUES (%s, (SELECT id FROM salvabolsa.categorias WHERE nombre=%s), %s, %s, %s, %s)
            RETURNING id
        """, (comercio, *valores)).fetchone()["id"]


def listar(conn, comercio, incluir_archivadas):
    return conn.execute(CONSULTA_PLANTILLAS + """
            WHERE p.comercio_id=%s AND (%s OR p.archivada_at IS NULL)
            ORDER BY p.creada_at, p.id
        """, (comercio, incluir_archivadas)).fetchall()


def editar(conn, plantilla_id, comercio, valores):
    conn.execute("""
            UPDATE salvabolsa.plantillas_bolsa
               SET categoria_id=(SELECT id FROM salvabolsa.categorias WHERE nombre=%s),
                   nombre=%s, contenido_posible=%s, alergenos=%s, valor_referencia_clp=%s
             WHERE id=%s AND comercio_id=%s AND archivada_at IS NULL
        """, (*valores, plantilla_id, comercio))


def archivar(conn, plantilla_id, comercio):
    conn.execute("""
            UPDATE salvabolsa.plantillas_bolsa SET archivada_at=statement_timestamp()
             WHERE id=%s AND comercio_id=%s AND archivada_at IS NULL
        """, (plantilla_id, comercio))


def publicacion(conn, publicacion_id):
    return conn.execute("""
            SELECT comercio_id, plantilla_id, cantidad_inicial, precio_clp, valor_minimo_clp,
                   inicio_at, fin_at
              FROM salvabolsa.publicaciones WHERE id=%s
        """, (publicacion_id,)).fetchone()


def detalle_publico(conn, publicacion_id):
    return conn.execute("""
        SELECT p.id, p.nombre, p.contenido_posible, p.alergenos, p.precio_clp, p.valor_minimo_clp,
               p.inicio_at, p.fin_at, p.limite_retiro_at, p.cierre_at, cat.nombre AS categoria,
               c.id AS comercio_id, c.nombre AS comercio_nombre, c.direccion, c.comuna, c.latitud, c.longitud,
               (SELECT count(*) FROM salvabolsa.bolsas b
                 WHERE b.publicacion_id=p.id AND b.estado='DISPONIBLE') AS disponibles
          FROM salvabolsa.publicaciones p
          JOIN salvabolsa.categorias cat ON cat.id=p.categoria_id
          JOIN salvabolsa.comercios c ON c.id=p.comercio_id
          JOIN salvabolsa.usuarios u ON u.id=c.usuario_id
         WHERE p.id=%s AND u.estado IN ('ACTIVA','BLOQUEADA')
    """, (publicacion_id,)).fetchone()


def comuna_vecino(conn, vecino_id):
    return conn.execute("SELECT comuna FROM salvabolsa.vecinos WHERE id=%s", (vecino_id,)).fetchone()


def publicaciones_cercanas(conn, ahora):
    return conn.execute("""
        SELECT p.id, p.nombre, p.precio_clp, p.valor_minimo_clp,
               p.inicio_at, p.fin_at, p.limite_retiro_at, p.cierre_at,
               c.id AS comercio_id, c.nombre AS comercio_nombre, c.direccion,
               c.comuna, c.latitud, c.longitud, cat.nombre AS categoria,
               stock.disponibles
          FROM salvabolsa.publicaciones p
          JOIN salvabolsa.comercios c ON c.id=p.comercio_id
          JOIN salvabolsa.usuarios u ON u.id=c.usuario_id
          JOIN salvabolsa.categorias cat ON cat.id=p.categoria_id
          JOIN (SELECT publicacion_id, count(*) AS disponibles
                  FROM salvabolsa.bolsas WHERE estado='DISPONIBLE'
                 GROUP BY publicacion_id) stock ON stock.publicacion_id=p.id
         WHERE p.fin_at > %s AND u.estado IN ('ACTIVA', 'BLOQUEADA')
    """, (ahora,)).fetchall()
