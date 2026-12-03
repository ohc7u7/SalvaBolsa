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
    respuesta = cliente.get("/vecinos/me", headers=firmar(uuid4(), rol="VECINO"))
    assert respuesta.status_code == 500
    assert respuesta.headers["content-type"].startswith("application/json")
    error = respuesta.json()
    assert error["code"] == "ERROR_INTERNO"
    assert error["details"] == []
    assert error["message"] and "privado" not in respuesta.text
    assert datetime.fromisoformat(error["timestamp"]).utcoffset() is not None


def test_validacion_identifica_campos_sin_repetir_datos(firmar):
    cliente = TestClient(app)
    res = cliente.patch("/vecinos/me", headers=firmar(uuid4(), rol="VECINO"),
                        json={"nombre": " ", "telefono": "dato-sensible"})
    assert res.status_code == 400
    detalles = res.json()["details"]
    assert {d["campo"] for d in detalles} == {"nombre", "telefono"}
    assert all(d["motivo"] for d in detalles)
    assert "dato-sensible" not in res.text
