import json
import os
from uuid import uuid4

import psycopg
import pytest
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from app.main import app
from app.nucleo.errores import ErrorAPI, esquema_invalido, respuesta_error
from app.servicios.auditoria import registrar
from app.servicios.reloj import ahora, SANTIAGO


@pytest.mark.parametrize("ruta", ["/comercios/me/plantillas", "/vecinos/me",
                                 "/vecinos/me/pedidos", "/comercios/me/publicaciones/abc/similar"])
def test_prefijo(ruta):
    cliente = TestClient(app)
    assert cliente.get(ruta).status_code == 404
    assert cliente.get("/api/v1" + ruta).status_code == 401


def test_docs_version_y_cors():
    cliente = TestClient(app)
    assert cliente.get("/docs").status_code == 200
    respuesta = cliente.get("/openapi.json", headers={"Origin": "http://localhost:5173"})
    assert respuesta.json()["info"]["version"] == "1.0.1"
    assert "X-Idempotency-Replayed" in respuesta.headers["access-control-expose-headers"]


def test_detalles_opcionales_no_compartidos():
    primero = ErrorAPI(400, "PRUEBA", "Prueba")
    primero.detalles.append({"campo": "a"})
    assert ErrorAPI(400, "PRUEBA", "Prueba").detalles == []
    assert json.loads(respuesta_error(None, primero).body)["details"] == [{"campo": "a"}]


def test_varios_errores_ocultan_secretos_objetos_y_ausentes():
    errores = [
        {"loc": ("body", "items", 0, "nombre"), "msg": "Muy largo", "input": "x" * 120},
        {"loc": ("query", "pagina"), "msg": "Numero invalido", "input": "abc"},
        {"loc": ("body", "perfil"), "msg": "Objeto invalido", "input": {"secreto": "privado"}},
        {"loc": ("body", "faltante"), "msg": "Requerido", "type": "missing", "input": {"otro": "privado"}},
        {"loc": ("path", "id"), "msg": "Requerido"},
        {"loc": ("body",), "msg": "Objeto requerido", "input": "cuerpo privado"},
    ]
    for campo in ("password", "contrasena", "refreshToken", "codigoRetiro", "urlRetorno"):
        errores.append({"loc": ("header", campo), "msg": "Invalido", "input": "privado"})
    for error in errores:
        error.setdefault("type", "value_error")
    respuesta = esquema_invalido(None, RequestValidationError(errores))
    detalles = json.loads(respuesta.body)["details"]
    assert respuesta.status_code == 400
    assert len(detalles) == len(errores)
    assert detalles[0]["campo"] == "items.0.nombre"
    assert detalles[1]["campo"] == "pagina"
    assert all(set(d) == {"campo", "motivo"} for d in detalles)
    assert all(d["motivo"] for d in detalles)
    assert b"privado" not in respuesta.body


@pytest.mark.parametrize("monto", [1.5, "100", True])
def test_auditoria_rechaza_importes_no_enteros(monto):
    with pytest.raises(TypeError):
        registrar(None, actor_tipo="SISTEMA", accion="prueba", entidad="prueba",
                  entidad_id=uuid4(), monto_clp=monto)


@pytest.mark.skipif(os.getenv("SALVA_TEST_POSTGRES") != "1", reason="Requiere PostgreSQL con 001 y 002")
def test_auditoria_y_reloj_con_rollback():
    correlacion = uuid4()
    with psycopg.connect(row_factory=dict_row) as conn:
        with conn.transaction(force_rollback=True):
            instante = ahora(conn)
            assert instante.tzinfo == SANTIAGO
            assert instante.tzinfo.key == "America/Santiago"
            registrar(conn, actor_tipo="SISTEMA", accion="prueba", entidad="prueba",
                      entidad_id="entidad", antes={"monto": 0}, despues={"monto": 1200},
                      monto_clp=1200, correlacion_id=correlacion)
            fila = conn.execute("SELECT * FROM salvabolsa.auditoria WHERE correlacion_id=%s",
                                (correlacion,)).fetchone()
            assert fila["antes"] == {"monto": 0}
            assert fila["despues"] == {"monto": 1200}
            assert fila["monto_clp"] == 1200
            assert fila["actor_tipo"] == "SISTEMA" and fila["actor_usuario_id"] is None
            registrar(conn, actor_tipo="SISTEMA", accion="prueba", entidad="prueba", entidad_id="otra")
        assert conn.execute("SELECT 1 FROM salvabolsa.auditoria WHERE correlacion_id=%s",
                            (correlacion,)).fetchone() is None
