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
