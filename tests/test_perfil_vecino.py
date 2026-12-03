import os
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from app.main import app

RUTA = "/vecinos/me"


def test_perfil_requiere_sesion_vecino(firmar):
    cliente = TestClient(app)
    assert cliente.get(RUTA).status_code == 401
    assert cliente.get(RUTA, headers=firmar(uuid4(), uuid4())).status_code == 403


@pytest.mark.skipif(os.getenv("SALVA_TEST_POSTGRES") != "1", reason="Requiere PostgreSQL")
def test_perfil_lee_solo_la_cuenta_autenticada(firmar):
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
            cliente = TestClient(app)
            res = cliente.get(RUTA, headers=firmar(uid, rol="VECINO"))
            assert res.status_code == 200
            assert res.json() == dict(usuarioId=str(uid), nombre="Ana", email=email,
                emailPendienteVerificacion="nuevo@example.invalid", telefono="+56912345678",
                comuna="PADRE_LAS_CASAS", estado="ACTIVA",
                preferencias=dict(anticipacionRecordatorioMin=30, canales=["EMAIL"]))
            assert cliente.get(RUTA, headers=firmar(uuid4(), rol="VECINO")).status_code == 404
        finally:
            conn.execute("DELETE FROM tokens_cuenta WHERE usuario_id=%s", (uid,))
            conn.execute("DELETE FROM preferencias_canal WHERE usuario_id=%s", (uid,))
            conn.execute("DELETE FROM vecinos WHERE id=%s", (uid,))
            conn.execute("DELETE FROM usuarios WHERE id=%s", (uid,))
            conn.commit()
