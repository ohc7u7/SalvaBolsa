import os
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from app.main import app

RUTA = "/api/v1/vecinos/me"


def test_perfil_requiere_sesion_vecino(firmar):
    cliente = TestClient(app)
    assert cliente.get(RUTA).status_code == 401
    assert cliente.get(RUTA, headers=firmar(uuid4(), uuid4())).status_code == 403


@pytest.fixture
def cuenta_vecino():
    if os.getenv("SALVA_TEST_POSTGRES") != "1":
        pytest.skip("Requiere PostgreSQL")
    uid = uuid4()
    email = f"{uid}@example.invalid"
    with psycopg.connect(options="-c search_path=salvabolsa,public") as conn:
        conn.execute("""
            INSERT INTO usuarios(id,email,nombre,telefono,password_hash,rol,estado)
            VALUES (%s,%s,'Ana','+56912345678','prueba','VECINO','ACTIVA')
        """, (uid,email))
        conn.execute("""
            INSERT INTO vecinos(id,comuna,recordatorio_id)
            SELECT %s,'Padre Las Casas',id FROM opciones_recordatorio WHERE minutos=30
        """, (uid,))
        conn.execute("INSERT INTO preferencias_canal VALUES (%s,'EMAIL',true),(%s,'SMS',false)", (uid,uid))
        conn.execute("""
            INSERT INTO tokens_cuenta(usuario_id,proposito,token_hash,email_destino,expira_at)
            VALUES (%s,'CAMBIAR_EMAIL',%s,'nuevo@example.invalid',now()+interval '5 minutes')
        """, (uid,uid.bytes))
        conn.commit()
        try:
            yield uid, email
        finally:
            conn.execute("DELETE FROM tokens_cuenta WHERE usuario_id=%s", (uid,))
            conn.execute("DELETE FROM preferencias_canal WHERE usuario_id=%s", (uid,))
            conn.execute("DELETE FROM vecinos WHERE id=%s", (uid,))
            conn.execute("DELETE FROM usuarios WHERE id=%s", (uid,))
            conn.commit()


def test_perfil_lee_solo_la_cuenta_autenticada(cuenta_vecino, firmar):
    uid, email = cuenta_vecino
    cliente = TestClient(app)
    res = cliente.get(RUTA, headers=firmar(uid, rol="VECINO"))
    assert res.status_code == 200
    assert res.json() == dict(usuarioId=str(uid), nombre="Ana", email=email,
        emailPendienteVerificacion="nuevo@example.invalid", telefono="+56912345678",
        comuna="PADRE_LAS_CASAS", estado="ACTIVA",
        preferencias=dict(anticipacionRecordatorioMin=30, canales=["EMAIL"]))
    assert cliente.get(RUTA, headers=firmar(uuid4(), rol="VECINO")).status_code == 404


def test_editar_y_volver_a_leer(cuenta_vecino, firmar):
    uid, email = cuenta_vecino
    cliente = TestClient(app)
    sesion = firmar(uid, rol="VECINO")
    cambios = dict(nombre="Rosa", telefono="+56987654321", comuna="TEMUCO", barrio="Centro",
                   preferencias=dict(anticipacionRecordatorioMin=30, canales=["PUSH", "SMS"]))
    res = cliente.patch(RUTA, json=cambios, headers=sesion)
    assert res.status_code == 200
    perfil = res.json()
    assert all(perfil[k] == v for k, v in cambios.items())
    assert perfil["email"] == email
    assert cliente.get(RUTA, headers=sesion).json() == perfil
    parcial = cliente.patch(RUTA, json={"barrio": "Norte"}, headers=sesion)
    assert parcial.json() == perfil | {"barrio": "Norte"}


def test_error_revierte_todo(cuenta_vecino, firmar):
    uid, _ = cuenta_vecino
    cliente = TestClient(app)
    sesion = firmar(uid, rol="VECINO")
    original = cliente.get(RUTA, headers=sesion).json()
    for invalido in [{"comuna": "OTRA"}, {"preferencias": {"anticipacionRecordatorioMin": 999999,
                                                           "canales": ["SMS"]}}]:
        res = cliente.patch(RUTA, json={"nombre": "Otro"} | invalido, headers=sesion)
        assert res.status_code == 422
        assert cliente.get(RUTA, headers=sesion).json() == original
    assert cliente.patch(RUTA, json={"barrio": "Sur"}).status_code == 401
    assert cliente.patch(RUTA, json={"barrio": "Sur"}, headers=firmar(uuid4(), uuid4())).status_code == 403


@pytest.mark.parametrize("campo", ["nombre", "barrio", "comuna", "telefono", "email"])
def test_perfil_rechaza_caracter_nulo(firmar, campo):
    res = TestClient(app).patch(RUTA, headers=firmar(uuid4(), rol="VECINO"), json={campo: "abc\x00"})
    assert res.status_code == 400
    assert res.json()["code"] == "VALIDACION_ESQUEMA"
    assert res.json()["details"][0]["campo"] == campo
