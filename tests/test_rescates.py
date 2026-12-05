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
    ruta = "/api/v1/vecinos/me/metricas"
    cabecera = firmar(titular, rol="VECINO")
    assert cliente.get(ruta, headers=cabecera).json() == {"bolsasRescatadas": 0, "ahorroAcumulado": 0}
    agregar(titular, "RETIRADO", [2990, 4500])
    agregar(otro, "RETIRADO", [1000])
    for estado in ["EN_CARRITO", "CONFIRMADO", "NO_RETIRADO", "ANULADO", "CANCELADO_REEMBOLSO"]:
        agregar(titular, estado, [2000])
    assert cliente.get(ruta, headers=cabecera).json() == {"bolsasRescatadas": 2, "ahorroAcumulado": 11510}


def test_pagina_de_pedidos_respeta_grupo_estado_y_vecino(pedidos):
    from app.servicios.compras_pagos import pagina_de_pedidos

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


def test_cinco_pedidos_sin_duplicados_y_con_importes_historicos(pedidos):
    from app.repositorios.pedidos import movimientos_de_pagina
    from app.servicios.compras_pagos import pagina_de_pedidos

    (vecino, otro), agregar = pedidos
    propios = {agregar(vecino, "CONFIRMADO", [1000, 1200, 1500]) for _ in range(5)}
    ajeno = agregar(otro, "CONFIRMADO", [4000])
    encontrados = []
    with psycopg.connect(row_factory=dict_row) as conn:
        for pagina, cantidad in enumerate([2, 2, 1, 0]):
            filas, total = pagina_de_pedidos(conn, vecino, "ACTIVOS", [], pagina, 2)
            assert total == 5 and len(filas) == cantidad
            ids = [fila["id"] for fila in filas]
            detalles, pagos, devoluciones = movimientos_de_pagina(conn, vecino, ids + [ajeno])
            assert not pagos and not devoluciones
            assert set(detalles) == set(ids)
            for fila in filas:
                assert fila["total_clp"] == 3700
                assert sorted(d["precio_clp"] for d in detalles[fila["id"]]) == [1000, 1200, 1500]
                assert fila["direccion_retiro_snapshot"] == "Centro"
                assert fila["nombre_comercio"] == "Panadería"
            encontrados.extend(ids)
    assert len(encontrados) == len(set(encontrados)) == 5
    assert set(encontrados) == propios


def test_reembolsos_usan_el_importe_registrado_y_los_intentos_reales(pedidos, firmar):
    from app.repositorios.pedidos import movimientos_de_pagina

    (vecino, otro), agregar = pedidos
    pedido = agregar(vecino, "NO_RETIRADO", [1995])
    with psycopg.connect(row_factory=dict_row) as conn:
        pago = conn.execute("""
            INSERT INTO pagos(pedido_id,proveedor,idempotencia,monto_clp,vence_at,estado,aplicado,aprobado_at)
            VALUES (%s,'prueba',gen_random_uuid(),1995,now(),'APROBADO',true,now()) RETURNING id
        """, (pedido,)).fetchone()["id"]
        liquidacion = conn.execute("""
            INSERT INTO liquidaciones(pedido_id,pago_id,tipo,total_clp,comercio_clp,vecino_clp,reembolso_pct)
            VALUES (%s,%s,'NO_RETIRO',1995,1396,599,30) RETURNING id
        """, (pedido,pago)).fetchone()["id"]
        conn.execute("""
            INSERT INTO reembolsos(pago_id,liquidacion_id,monto_clp,motivo,idempotencia)
            VALUES (%s,%s,599,'NO_RETIRO',gen_random_uuid())
        """, (pago,liquidacion))
        _, pagos, reembolsos = movimientos_de_pagina(conn,vecino,[pedido])
        assert len(pagos[pedido]) == 1
        assert len(reembolsos[pedido]) == 1
        devolucion = reembolsos[pedido][0]
        assert (devolucion["monto_clp"], devolucion["comercio_clp"], devolucion["intentos"]) == (599,1396,0)
        assert movimientos_de_pagina(conn,otro,[pedido]) == ({},{},{})
        operacion = conn.execute("""
            INSERT INTO operaciones_pasarela(tipo,reembolso_id,idempotencia,proveedor,reintentar_hasta)
            VALUES ('REEMBOLSO',%s,gen_random_uuid(),'prueba',now()+interval '24 hours') RETURNING id
        """, (devolucion["id"],)).fetchone()["id"]
        conn.execute("""
            INSERT INTO intentos_pasarela(operacion_id,numero,iniciado_at,resultado)
            VALUES (%s,1,now(),'SIN_RESPUESTA')
        """, (operacion,))
        conn.execute("UPDATE reembolsos SET estado='REINTENTANDO' WHERE id=%s", (devolucion["id"],))
        res = TestClient(app).get("/api/v1/vecinos/me/pedidos?grupo=HISTORIAL", headers=firmar(vecino, rol="VECINO"))
        assert res.status_code == 200, res.text
        compra = res.json()["items"][0]
        assert compra["liquidacion"]["compensacionComercio"] == 1396
        reembolso = compra["reembolsos"][0]
        assert (reembolso["monto"], reembolso["estado"], reembolso["intentos"]) == (599,"REINTENTANDO",1)
        assert "completadoEn" not in reembolso


def test_historial_http_paginado(pedidos, firmar):
    (titular, otro), agregar = pedidos
    cliente = TestClient(app)
    url = "/api/v1/vecinos/me/pedidos"
    headers = firmar(titular, rol="VECINO")
    assert cliente.get(url, headers=headers).json() == {
        "items": [], "meta": {"page": 0, "size": 20, "totalItems": 0, "totalPages": 0}}
    propios = {str(agregar(titular, "CONFIRMADO", [1000, 1200, 1500])) for _ in range(5)}
    agregar(otro, "EN_CARRITO", [4000])
    vistos = []
    for page, cantidad in enumerate([2, 2, 1, 0]):
        res = cliente.get(url, params={"size": 2, "page": page}, headers=headers)
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["meta"] == {"page": page, "size": 2, "totalItems": 5, "totalPages": 3}
        assert len(data["items"]) == cantidad
        for pedido in data["items"]:
            vistos.append(pedido["pedidoId"])
            assert pedido["total"] == 3700 and len(pedido["items"]) == 3
            assert pedido["reembolsos"] == [] and pedido["comercio"]["direccion"] == "Centro"
            assert all(i["estadoBolsa"] == "RESERVADA" for i in pedido["items"])
            assert "pago" not in pedido
    assert set(vistos) == propios and len(vistos) == 5
    res = cliente.get(url, params=[("estado","RETIRADA"),("estado","ANULADA")], headers=headers)
    assert res.json()["meta"]["totalItems"] == 0
    for invalido in [{"page": -1}, {"page": 2**31}, {"size": 0}, {"size": 101}, {"estado": "OTRO"}]:
        assert cliente.get(url, params=invalido, headers=headers).status_code == 400
    assert cliente.get(url).status_code == 401
    assert cliente.get(url, headers=firmar(uuid4(), uuid4())).status_code == 403


@pytest.mark.parametrize("estado", ["ANULADO", "CANCELADO_REEMBOLSO"])
@pytest.mark.parametrize("segundos,esperado", [(-1,"DISPONIBLE"), (0,"EXPIRADA"), (1,"EXPIRADA")])
def test_reserva_liberada(pedidos, firmar, estado, segundos, esperado):
    (vecino, _), agregar = pedidos
    pedido = agregar(vecino, estado, [3000])
    with psycopg.connect() as conn:
        conn.execute("""
            UPDATE reservas r SET estado='LIBERADA', cerrada_at=pub.fin_at + %s * interval '1 second'
            FROM detalles_pedido d JOIN publicaciones pub ON pub.id=d.publicacion_id
            WHERE r.detalle_id=d.id AND d.pedido_id=%s
        """, (segundos, pedido))
    respuesta = TestClient(app).get("/api/v1/vecinos/me/pedidos", headers=firmar(vecino, rol="VECINO"))
    assert respuesta.status_code == 200
    compra = respuesta.json()["items"][0]
    assert compra["items"][0]["estadoBolsa"] == esperado
    if estado == "CANCELADO_REEMBOLSO":
        assert compra["insignia"] == "Cancelado · Reembolsado"


def test_anulado_recupera_tres_quitadas_y_excluye_vacios(pedidos, firmar):
    (vecino, _), agregar = pedidos
    agregar(vecino, "ANULADO", [])
    carrito = agregar(vecino, "EN_CARRITO", [1000])
    anulado = agregar(vecino, "ANULADO", [1000, 2000, 3000, 4000])
    with psycopg.connect() as conn:
        conn.execute("""
            UPDATE detalles_pedido SET quitado_at=now() + precio_clp * interval '1 second'
            WHERE pedido_id=ANY(%s)
        """, ([anulado, carrito],))
    respuesta = TestClient(app).get("/api/v1/vecinos/me/pedidos?size=1", headers=firmar(vecino, rol="VECINO"))
    pagina = respuesta.json()
    assert pagina["meta"]["totalItems"] == 1
    assert [i["precioRemate"] for i in pagina["items"][0]["items"]] == [4000, 3000, 2000]


@pytest.mark.parametrize("segundos,esperado", [(-1, "DISPONIBLE"), (0, "EXPIRADA")])
def test_fecha_del_detalle_quitado_suple_el_cierre_de_la_reserva(pedidos, firmar, segundos, esperado):
    (vecino, _), agregar = pedidos
    pedido = agregar(vecino, "ANULADO", [3000])
    with psycopg.connect() as conn:
        conn.execute("""
            UPDATE detalles_pedido d SET quitado_at=p.fin_at + %s * interval '1 second'
            FROM publicaciones p WHERE p.id=d.publicacion_id AND d.pedido_id=%s
        """, (segundos, pedido))
        conn.execute("""
            UPDATE reservas r SET estado='LIBERADA', cerrada_at=NULL
            FROM detalles_pedido d WHERE r.detalle_id=d.id AND d.pedido_id=%s
        """, (pedido,))
    res = TestClient(app).get("/api/v1/vecinos/me/pedidos", headers=firmar(vecino, rol="VECINO"))
    assert res.status_code == 200
    assert res.json()["items"][0]["items"][0]["estadoBolsa"] == esperado


def test_paginacion_excluye_solo_el_pedido_irrepresentable(pedidos, firmar):
    (titular, otro), agregar = pedidos
    primero = agregar(titular, "CONFIRMADO", [1000])
    invalido = agregar(titular, "ANULADO", [2000])
    segundo = agregar(titular, "CONFIRMADO", [3000])
    ajeno = agregar(otro, "CONFIRMADO", [4000])
    with psycopg.connect() as conn:
        # Reserva liberada sin fecha de cierre ni de retiro del carrito.
        conn.execute("""
            UPDATE reservas r SET estado='LIBERADA', cerrada_at=NULL
            FROM detalles_pedido d WHERE r.detalle_id=d.id AND d.pedido_id=%s
        """, (invalido,))
        conn.execute("UPDATE pedidos SET creado_at=now()+interval '1 minute' WHERE id=%s", (segundo,))

    cliente = TestClient(app)
    url = "/api/v1/vecinos/me/pedidos"
    cabecera = firmar(titular, rol="VECINO")
    for pagina, esperados in enumerate([[str(segundo)], [str(primero)], []]):
        respuesta = cliente.get(url, headers=cabecera, params={"page": pagina, "size": 1})
        assert respuesta.status_code == 200
        datos = respuesta.json()
        assert [p["pedidoId"] for p in datos["items"]] == esperados
        assert datos["meta"] == {"page": pagina, "size": 1, "totalItems": 2, "totalPages": 2}
    for pedido in (primero, segundo):
        assert cliente.get(f"{url}/{pedido}", headers=cabecera).status_code == 200
    respuesta = cliente.get(url, headers=firmar(otro, rol="VECINO"))
    assert [p["pedidoId"] for p in respuesta.json()["items"]] == [str(ajeno)]
