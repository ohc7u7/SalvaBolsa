import os
from contextlib import nullcontext
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from app.main import app


@pytest.fixture
def pedidos(monkeypatch):
    """Datos de lectura aislados en PostgreSQL, revertidos al terminar."""
    if os.getenv("SALVA_TEST_POSTGRES") != "1":
        pytest.skip("Requiere PostgreSQL")
    with psycopg.connect(row_factory=dict_row) as conn, conn.transaction(force_rollback=True):
        conn.execute("SET LOCAL search_path=salvabolsa,public")
        vecinos = []
        for rol in ["VECINO", "VECINO", "COMERCIO"]:
            uid = uuid4()
            conn.execute("""
                INSERT INTO usuarios(id,email,nombre,telefono,password_hash,rol)
                VALUES (%s,%s,'Prueba','+56912345678','prueba',%s)
            """, (uid, f"{uid}@example.invalid", rol))
            if rol == "VECINO":
                conn.execute("""
                    INSERT INTO vecinos(id,comuna,recordatorio_id)
                    SELECT %s,'Temuco',id FROM opciones_recordatorio WHERE minutos=30
                """, (uid,))
                vecinos.append(uid)
        comercio = conn.execute("""
            INSERT INTO comercios(usuario_id,rut,credencial_comercial,nombre,direccion,comuna,
                telefono,latitud,longitud,cierre_habitual,retiro_inicio_habitual,retiro_fin_habitual)
            VALUES (%s,%s,'prueba','Panadería','Centro','Temuco','+56912345678',-38,-72,
                    '20:00','16:00','19:00') RETURNING id
        """, (uid, uuid4().hex[:12])).fetchone()["id"]
        politica = conn.execute("""
            INSERT INTO politicas_negocio(vigente_desde,regla_credencial_comercial,umbral_transferencia_clp)
            VALUES (now(),'prueba',5000) RETURNING id
        """).fetchone()["id"]
        plantilla = conn.execute("""
            INSERT INTO plantillas_bolsa(comercio_id,categoria_id,nombre,contenido_posible,alergenos,valor_referencia_clp)
            SELECT %s,id,'Pan','Hallullas','["GLUTEN"]',9500 FROM categorias WHERE nombre='Abarrotes'
            RETURNING id
        """, (comercio,)).fetchone()["id"]
        oferta = conn.execute("""
            INSERT INTO publicaciones(comercio_id,plantilla_id,categoria_id,politica_id,nombre,
                contenido_posible,alergenos,precio_clp,valor_minimo_clp,cantidad_inicial,fecha_local,
                inicio_at,fin_at,cierre_at,limite_retiro_at,declaracion_version,declaracion_aceptada_at)
            SELECT comercio_id,id,categoria_id,%s,nombre,contenido_posible,alergenos,3000,9500,10,
                DATE '2026-12-02','2026-12-02 12:00-03','2026-12-02 13:00-03',
                '2026-12-02 14:00-03','2026-12-02 13:15-03','prueba',now()
            FROM plantillas_bolsa WHERE id=%s RETURNING id
        """, (politica, plantilla)).fetchone()["id"]

        def agregar(vecino, estado, precios):
            pedido = conn.execute("""
                INSERT INTO pedidos(numero,vecino_id,comercio_id,politica_id,estado,total_clp,
                    vence_retencion_at,inicio_retiro_at,limite_retiro_at,cierre_at,direccion_retiro_snapshot,
                    aceptacion_version,aceptacion_at)
                VALUES (%s,%s,%s,%s,%s,%s,now(),now(),now(),now(),'Centro','prueba',now()) RETURNING id
            """, (uuid4().hex[:20], vecino, comercio, politica, estado, sum(precios))).fetchone()["id"]
            for precio in precios:
                detalle = conn.execute("""
                    INSERT INTO detalles_pedido(pedido_id,publicacion_id,precio_clp,valor_minimo_clp)
                    VALUES (%s,%s,%s,9500) RETURNING id
                """, (pedido, oferta, precio)).fetchone()["id"]
                bolsa = conn.execute("INSERT INTO bolsas(publicacion_id) VALUES (%s) RETURNING id",
                                     (oferta,)).fetchone()["id"]
                conn.execute("""
                    INSERT INTO reservas(detalle_id,bolsa_id,retenida_at,vence_at)
                    VALUES (%s,%s,now(),now()+interval '10 minutes')
                """, (detalle, bolsa))
            return pedido

        monkeypatch.setattr(psycopg, "connect", lambda **kwargs: nullcontext(conn))
        yield vecinos, agregar


def test_metricas_usan_precios_de_cada_unidad_retirada(pedidos, firmar):
    (titular, otro), agregar = pedidos
    cliente = TestClient(app)
    ruta = "/vecinos/me/metricas"
    cabecera = firmar(titular, rol="VECINO")
    assert cliente.get(ruta, headers=cabecera).json() == {"bolsasRescatadas": 0, "ahorroAcumulado": 0}
    agregar(titular, "RETIRADO", [2990, 4500])
    agregar(otro, "RETIRADO", [1000])
    for estado in ["EN_CARRITO", "CONFIRMADO", "NO_RETIRADO", "ANULADO", "CANCELADO_REEMBOLSO"]:
        agregar(titular, estado, [2000])
    assert cliente.get(ruta, headers=cabecera).json() == {"bolsasRescatadas": 2, "ahorroAcumulado": 11510}


def test_pagina_de_pedidos_respeta_grupo_estado_y_vecino(pedidos):
    from app.historial import pagina_de_pedidos

    (titular, otro), agregar = pedidos
    activo = agregar(titular, "CONFIRMADO", [3000])
    retirado = agregar(titular, "RETIRADO", [4000])
    agregar(otro, "CONFIRMADO", [3500])
    with psycopg.connect(row_factory=dict_row) as conn:
        filas, total = pagina_de_pedidos(conn, titular, "ACTIVOS", [], 0, 20)
        assert total == 1 and filas[0]["id"] == activo
        filas, total = pagina_de_pedidos(conn, titular, "HISTORIAL", ["RETIRADA"], 0, 20)
        assert total == 1 and filas[0]["id"] == retirado
        filas, total = pagina_de_pedidos(conn, titular, "TODOS", [], 3, 1)
        assert filas == [] and total == 2
        filas, total = pagina_de_pedidos(conn, titular, "ACTIVOS", ["RETIRADA"], 0, 20)
        assert filas == [] and total == 0
