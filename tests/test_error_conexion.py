from datetime import datetime
from uuid import uuid4

import psycopg
import pytest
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


def test_validacion_identifica_campos_sin_repetir_datos(firmar):
    cliente = TestClient(app)
    res = cliente.patch("/api/v1/vecinos/me", headers=firmar(uuid4(), rol="VECINO"),
                        json={"nombre": " ", "telefono": "dato-sensible"})
    assert res.status_code == 400
    detalles = res.json()["details"]
    assert {d["campo"] for d in detalles} == {"nombre", "telefono"}
    assert all(d["motivo"] for d in detalles)
    assert "dato-sensible" not in res.text


def test_ruta_y_metodo_devuelven_error_estandar():
    cliente = TestClient(app)
    for res, estado, codigo in [
        (cliente.get("/ruta-inexistente"), 404, "RECURSO_NO_ENCONTRADO"),
        (cliente.delete("/api/v1/vecinos/me"), 405, "METODO_NO_PERMITIDO"),
    ]:
        assert res.status_code == estado
        assert res.json()["code"] == codigo
        assert set(res.json()) == {"code", "message", "details", "timestamp"}
    assert "Allow" in res.headers


@pytest.mark.parametrize("origen,permitido", [("http://localhost:5173", True), ("https://otro.example", False)])
def test_excepcion_inesperada_devuelve_error_estandar(monkeypatch, firmar, origen, permitido):
    def fallo(**kwargs):
        raise RuntimeError("dato privado")
    monkeypatch.setattr(psycopg, "connect", fallo)
    cliente = TestClient(app, raise_server_exceptions=False)
    cabeceras = firmar(uuid4(), rol="VECINO") | {"Origin": origen}
    res = cliente.get("/api/v1/vecinos/me", headers=cabeceras)
    assert res.headers.get("access-control-allow-origin") == (origen if permitido else None)
    if permitido:
        assert "Origin" in res.headers["vary"]
    assert res.status_code == 500 and res.json()["code"] == "ERROR_INTERNO"
    assert "dato privado" not in res.text


@pytest.mark.parametrize("cuerpo", [b'{"nombre":"\xff"}', '{"nombre":"Ana"}'.encode("utf-16")])
def test_json_con_codificacion_invalida(cuerpo, firmar):
    cabeceras = firmar(uuid4(), rol="VECINO") | {"Content-Type": "application/json"}
    res = TestClient(app).patch("/api/v1/vecinos/me", content=cuerpo, headers=cabeceras)
    assert res.status_code == 400
    error = res.json()
    assert set(error) == {"code", "message", "details", "timestamp"}
    assert error["code"] == "VALIDACION_ESQUEMA"
    assert error["details"][0]["campo"] == "body"


@pytest.mark.parametrize("ruta,permitidos", [
    ("/api/v1/vecinos/me", {"GET", "PATCH"}),
    ("/api/v1/comercios/me/plantillas", {"GET", "POST"}),
    (f"/api/v1/comercios/me/plantillas/{uuid4()}", {"GET", "PUT"}),
    ("/openapi.json", {"GET", "HEAD"}),
])
def test_allow_incluye_todos_los_metodos_de_la_ruta(ruta, permitidos):
    res = TestClient(app).delete(ruta)
    assert res.status_code == 405
    assert {m.strip() for m in res.headers["allow"].split(",")} == permitidos
