from datetime import datetime
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from app.main import app


def test_conexion_caida_devuelve_error_json(monkeypatch, firmar):
    def sin_conexion(*args, **kwargs):
        raise psycopg.OperationalError("detalle privado de conexión")

    monkeypatch.setattr(psycopg, "connect", sin_conexion)
    cliente = TestClient(app, raise_server_exceptions=False)
    respuesta = cliente.get("/api/v1/vecinos/me", headers=firmar(uuid4(), rol="VECINO"))
    assert respuesta.status_code == 500
    assert respuesta.headers["content-type"].startswith("application/json")
    error = respuesta.json()
    assert error["code"] == "ERROR_INTERNO"
    assert error["details"] == []
    assert error["message"] and "privado" not in respuesta.text
    assert datetime.fromisoformat(error["timestamp"]).utcoffset() is not None
