from psycopg.types.json import Jsonb


def registrar(conn, *, actor_tipo, accion, entidad, entidad_id,
              actor_usuario_id=None, antes=None, despues=None, monto_clp=None,
              correlacion_id=None):
    if monto_clp is not None and type(monto_clp) is not int:
        raise TypeError("monto_clp debe ser int o None")
    conn.execute("""
        INSERT INTO salvabolsa.auditoria
            (actor_tipo, accion, entidad, entidad_id, actor_usuario_id,
             antes, despues, monto_clp, correlacion_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s, gen_random_uuid()))
    """, (actor_tipo, accion, entidad, str(entidad_id), actor_usuario_id,
          Jsonb(antes) if antes is not None else None,
          Jsonb(despues) if despues is not None else None, monto_clp, correlacion_id))
