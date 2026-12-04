import os
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.main import app

BASE = "/api/v1/comercios/me/plantillas"
DATOS = {"nombre": "Pan del día", "categoria": "PANADERIA_PASTELERIA",
         "descripcionContenido": "Puede incluir hallullas", "alergenos": ["GLUTEN", "HUEVO"],
         "valorReferencia": 9500}


def test_sesion_y_validacion_http(firmar):
    cliente = TestClient(app)
    sub, cid = uuid4(), uuid4()
    for headers, estado, codigo in [
        ({}, 401, "NO_AUTENTICADO"),
        ({"Authorization": "Bearer invalido"}, 401, "CREDENCIALES_INVALIDAS"),
        (firmar(sub, cid, segundos=-10), 401, "TOKEN_EXPIRADO"),
        (firmar(sub, cid, rol="VECINO"), 403, "ROL_NO_PERMITIDO"),
        (firmar(sub, cid), 400, "VALIDACION_ESQUEMA"),
    ]:
        res = cliente.get(BASE + "/abc", headers=headers)
        assert (res.status_code, res.json()["code"]) == (estado, codigo)
    for payload in [{}, DATOS | {"alergenos": ["OTRO"]}]:
        assert cliente.post(BASE, headers=firmar(sub, cid), json=payload).status_code == 400


@pytest.fixture
def comercios():
    usuarios, locales = [], []
    with psycopg.connect(options="-c search_path=salvabolsa,public") as conn:
        for _ in range(2):
            uid = conn.execute("""
                INSERT INTO usuarios(email,nombre,telefono,password_hash,rol)
                VALUES (%s,'Prueba','+56912345678','prueba','COMERCIO') RETURNING id
            """, (f"{uuid4()}@example.invalid",)).fetchone()[0]
            cid = conn.execute("""
                INSERT INTO comercios(usuario_id,rut,credencial_comercial,nombre,direccion,comuna,
                   telefono,latitud,longitud,cierre_habitual,retiro_inicio_habitual,retiro_fin_habitual)
                VALUES (%s,%s,'prueba','Prueba','Prueba','Temuco','+56912345678',
                   -38,-72,'20:00','16:00','19:00') RETURNING id
            """, (uid, uuid4().hex[:12])).fetchone()[0]
            usuarios.append(uid)
            locales.append(cid)
    try:
        yield list(zip(usuarios, locales))
    finally:
        with psycopg.connect(options="-c search_path=salvabolsa,public") as conn:
            conn.execute("DELETE FROM plantillas_bolsa WHERE comercio_id=ANY(%s)", (locales,))
            conn.execute("DELETE FROM comercios WHERE id=ANY(%s)", (locales,))
            conn.execute("DELETE FROM usuarios WHERE id=ANY(%s)", (usuarios,))


@pytest.mark.skipif(os.getenv("SALVA_TEST_POSTGRES") != "1", reason="Requiere base local migrada")
def test_crear_consultar_y_aislar(comercios, firmar):
    cliente = TestClient(app)
    titular, otro = [firmar(*cuenta) for cuenta in comercios]
    creada = cliente.post(BASE, json=DATOS, headers=titular)
    assert creada.status_code == 201, creada.text
    bolsa = creada.json()
    assert bolsa["creadaEn"] == bolsa["actualizadaEn"]
    assert bolsa["archivada"] is False
    for campo, valor in DATOS.items():
        assert bolsa[campo] == valor
    ruta = BASE + "/" + bolsa["plantillaId"]
    propia = cliente.get(ruta, headers=titular)
    assert propia.status_code == 200
    assert propia.json() == bolsa
    ajena = cliente.get(ruta, headers=otro)
    assert (ajena.status_code, ajena.json()["code"]) == (403, "RECURSO_AJENO")
    ausente = cliente.get(BASE + "/" + str(uuid4()), headers=titular)
    assert (ausente.status_code, ausente.json()["code"]) == (404, "RECURSO_NO_ENCONTRADO")


@pytest.mark.skipif(os.getenv("SALVA_TEST_POSTGRES") != "1", reason="Requiere base local migrada")
def test_listar_plantillas(comercios, firmar):
    cliente = TestClient(app)
    titular, otro = [firmar(*cuenta) for cuenta in comercios]
    assert cliente.get(BASE, headers=titular).json() == []
    activa = cliente.post(BASE, json=DATOS, headers=titular).json()
    oculta = cliente.post(BASE, json=DATOS, headers=titular).json()
    cliente.post(BASE, json=DATOS, headers=otro).raise_for_status()
    with psycopg.connect() as conn:
        conn.execute("UPDATE salvabolsa.plantillas_bolsa SET archivada_at=now() WHERE id=%s",
                     (oculta["plantillaId"],))
    assert cliente.get(BASE, headers=titular).json() == [activa]
    todas = cliente.get(BASE, params={"incluirArchivadas": "true"}, headers=titular).json()
    assert {p["plantillaId"]: p["archivada"] for p in todas} == {
        activa["plantillaId"]: False, oculta["plantillaId"]: True,
    }


@pytest.mark.skipif(os.getenv("SALVA_TEST_POSTGRES") != "1", reason="Requiere base local migrada")
def test_editar_plantilla(comercios, firmar):
    cliente = TestClient(app)
    titular, otro = [firmar(*cuenta) for cuenta in comercios]
    inicial = cliente.post(BASE, json=DATOS, headers=titular).json()
    ruta = BASE + "/" + inicial["plantillaId"]
    cambios = dict(nombre="Bolsa nueva", categoria="LACTEOS", descripcionContenido="Puede incluir yogur",
                   alergenos=["LECHE_LACTOSA"], valorReferencia=2800)
    assert cliente.put(ruta, json=cambios, headers=otro).status_code == 403
    assert cliente.put(ruta, json={"nombre": "Parcial"}, headers=titular).status_code == 400
    assert cliente.get(ruta, headers=titular).json() == inicial
    assert cliente.put(BASE + "/" + str(uuid4()), json=cambios, headers=titular).status_code == 404
    resultado = cliente.put(ruta, json=cambios, headers=titular)
    assert resultado.status_code == 200
    editada = resultado.json()
    assert editada == inicial | cambios | {"actualizadaEn": editada["actualizadaEn"]}
    assert editada["actualizadaEn"] > inicial["actualizadaEn"]
    assert cliente.get(ruta, headers=titular).json() == editada


@pytest.mark.skipif(os.getenv("SALVA_TEST_POSTGRES") != "1", reason="Requiere base local migrada")
def test_archivar_plantilla(comercios, firmar):
    cliente = TestClient(app)
    titular, otro = [firmar(*cuenta) for cuenta in comercios]
    inicial = cliente.post(BASE, json=DATOS, headers=titular).json()
    ruta = BASE + "/" + inicial["plantillaId"]
    assert cliente.post(ruta + "/archivar", headers=otro).status_code == 403
    assert cliente.get(ruta, headers=titular).json() == inicial
    assert cliente.post(BASE + "/" + str(uuid4()) + "/archivar", headers=titular).status_code == 404
    resultado = cliente.post(ruta + "/archivar", headers=titular)
    assert resultado.status_code == 200
    archivada = resultado.json()
    assert archivada == inicial | {"archivada": True, "actualizadaEn": archivada["actualizadaEn"]}
    assert cliente.get(BASE, headers=titular).json() == []
    assert cliente.get(BASE + "?incluirArchivadas=true", headers=titular).json() == [archivada]
    assert cliente.post(ruta + "/archivar", headers=titular).json() == archivada
    assert cliente.get(ruta, headers=titular).json() == archivada


@pytest.mark.skipif(os.getenv("SALVA_TEST_POSTGRES") != "1", reason="Requiere base local migrada")
def test_publicacion_conserva_datos_originales(comercios, firmar, monkeypatch):
    from contextlib import nullcontext
    from psycopg.rows import dict_row

    cliente = TestClient(app)
    titular = firmar(*comercios[0])
    plantilla = cliente.post(BASE, json=DATOS, headers=titular).json()
    ruta = BASE + "/" + plantilla["plantillaId"]
    with psycopg.connect(options="-c search_path=salvabolsa,public") as conn, conn.transaction(force_rollback=True):
        politica = conn.execute("""
            INSERT INTO politicas_negocio(vigente_desde, regla_credencial_comercial, umbral_transferencia_clp)
            VALUES (now(), 'Prueba', 5000) RETURNING id
        """).fetchone()[0]
        publicacion = conn.execute("""
            INSERT INTO publicaciones(comercio_id, plantilla_id, categoria_id, politica_id,
                nombre, contenido_posible, alergenos, precio_clp, valor_minimo_clp, cantidad_inicial,
                fecha_local, inicio_at, fin_at, cierre_at, limite_retiro_at, declaracion_version,
                declaracion_aceptada_at)
            SELECT comercio_id, id, categoria_id, %s, nombre, contenido_posible, alergenos,
                4000, valor_referencia_clp, 1, DATE '2026-12-02', '2026-12-02 12:00-03',
                '2026-12-02 13:00-03', '2026-12-02 14:00-03', '2026-12-02 13:15-03', 'prueba', now()
            FROM plantillas_bolsa WHERE id=%s RETURNING id
        """, (politica, plantilla["plantillaId"])).fetchone()[0]
        consulta = "SELECT * FROM publicaciones WHERE id=%s"
        original = conn.execute(consulta, (publicacion,)).fetchone()
        # La API y la prueba ven la misma transacción; el rollback incluye la política inmutable.
        conn.row_factory = dict_row
        monkeypatch.setattr(psycopg, "connect", lambda **kwargs: nullcontext(conn))
        ruta_similar = f"/api/v1/comercios/me/publicaciones/{publicacion}/similar"
        copia = cliente.get(ruta_similar, headers=titular)
        assert copia.status_code == 200
        borrador = copia.json()["borrador"]
        assert copia.json()["publicacionOrigenId"] == str(publicacion)
        assert borrador["plantillaId"] == plantilla["plantillaId"]
        assert (borrador["cantidad"], borrador["precioRemate"], borrador["valorMinimoGarantizado"]) == (1, 4000, 9500)
        assert cliente.get(ruta_similar, headers=firmar(*comercios[1])).status_code == 403
        inexistente = f"/api/v1/comercios/me/publicaciones/{uuid4()}/similar"
        assert cliente.get(inexistente, headers=titular).status_code == 404
        assert conn.execute("SELECT count(*) AS total FROM publicaciones WHERE comercio_id=%s",
                            (comercios[0][1],)).fetchone()["total"] == 1
        cliente.put(ruta, json=DATOS | {"nombre": "Otro nombre"}, headers=titular).raise_for_status()
        cliente.post(ruta + "/archivar", headers=titular).raise_for_status()
        from psycopg.rows import tuple_row
        conn.row_factory = tuple_row
        assert conn.execute(consulta, (publicacion,)).fetchone() == original


@pytest.mark.skipif(os.getenv("SALVA_TEST_POSTGRES") != "1", reason="Requiere base local migrada")
def test_editar_plantilla_archivada(comercios, firmar):
    cliente = TestClient(app)
    titular, otro = [firmar(*cuenta) for cuenta in comercios]
    inicial = cliente.post(BASE, json=DATOS, headers=titular).json()
    ruta = BASE + "/" + inicial["plantillaId"]
    archivo = cliente.post(ruta + "/archivar", headers=titular)
    archivo.raise_for_status()
    cambios = DATOS | {"nombre": "Nombre nuevo"}
    assert cliente.put(ruta, json=cambios, headers=otro).status_code == 403
    respuesta = cliente.put(ruta, json=cambios, headers=titular)
    assert respuesta.status_code == 409
    assert respuesta.json()["code"] == "TRANSICION_NO_PERMITIDA"
    assert cliente.get(ruta, headers=titular).json() == archivo.json()


@pytest.mark.parametrize("campo", ["nombre", "descripcionContenido"])
@pytest.mark.parametrize("metodo", ["POST", "PUT"])
def test_rechaza_texto_con_caracter_nulo(firmar, campo, metodo):
    ruta = BASE if metodo == "POST" else f"{BASE}/{uuid4()}"
    res = TestClient(app).request(metodo, ruta, json=DATOS | {campo: "Pan\x00 fresco"},
                                  headers=firmar(uuid4(), uuid4()))
    assert res.status_code == 400
    assert res.json()["code"] == "VALIDACION_ESQUEMA"
    assert res.json()["details"][0]["campo"] == campo
