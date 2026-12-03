import os
from uuid import uuid4

import psycopg
import pytest


@pytest.mark.skipif(os.getenv("SALVA_TEST_POSTGRES") != "1", reason="Requiere base local migrada")
def test_fechas_al_crear_editar_y_archivar():
    with psycopg.connect() as conn, conn.transaction(force_rollback=True):
        conn.execute("SET LOCAL search_path TO salvabolsa, public")
        usuario = conn.execute("""
            INSERT INTO usuarios(email,nombre,telefono,password_hash,rol)
            VALUES (%s,'Prueba','+56912345678','solo-prueba','COMERCIO') RETURNING id
        """, (f"{uuid4()}@example.invalid",)).fetchone()[0]
        comercio = conn.execute("""
            INSERT INTO comercios(usuario_id,rut,credencial_comercial,nombre,direccion,comuna,
                telefono,latitud,longitud,cierre_habitual,retiro_inicio_habitual,retiro_fin_habitual)
            VALUES (%s,%s,'prueba','Prueba','Prueba','Temuco','+56912345678',
                -38,-72,'20:00','16:00','19:00') RETURNING id
        """, (usuario, uuid4().hex[:12])).fetchone()[0]
        plantilla, creada, actualizada = conn.execute("""
            INSERT INTO plantillas_bolsa(comercio_id,categoria_id,nombre,contenido_posible,
                alergenos,valor_referencia_clp)
            SELECT %s,id,'Pan','Hallullas','GLUTEN',1000 FROM categorias WHERE nombre='Abarrotes'
            RETURNING id, creada_at, actualizada_at
        """, (comercio,)).fetchone()
        assert creada == actualizada
        for cambio in ["nombre='Otro'", "archivada_at=statement_timestamp()"]:
            original, nueva = conn.execute(
                f"UPDATE plantillas_bolsa SET {cambio} WHERE id=%s RETURNING creada_at, actualizada_at",
                (plantilla,),
            ).fetchone()
            assert original == creada
            assert nueva > actualizada
            actualizada = nueva


@pytest.mark.skipif(os.getenv("SALVA_TEST_POSTGRES") != "1", reason="Requiere PostgreSQL")
def test_conexiones_usan_el_esquema_del_backend():
    from app.nucleo.conexion import conexion, lectura_consistente

    for conectar in (conexion, lectura_consistente):
        with conectar() as conn:
            assert conn.execute("SHOW search_path").fetchone()["search_path"] == "salvabolsa,public"
            if conectar == lectura_consistente:
                assert conn.execute("SHOW transaction_isolation").fetchone()["transaction_isolation"] == "repeatable read"
