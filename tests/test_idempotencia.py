from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
from threading import Event
from uuid import uuid1, uuid4

import psycopg
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from app.nucleo.errores import ErrorAPI, respuesta_error
from app.servicios.idempotencia import (
    Respuesta, _hash_cuerpo, a_json, clave_obligatoria, clave_opcional, ejecutar,
)


@pytest.fixture
def cliente_claves():
    api = FastAPI()
    api.add_exception_handler(ErrorAPI, respuesta_error)

    @api.get("/obligatoria")
    def obligatoria(clave=Depends(clave_obligatoria)):
        return {"clave": str(clave)}

    @api.get("/opcional")
    def opcional(clave=Depends(clave_opcional)):
        return {"clave": str(clave) if clave else None}

    return TestClient(api)


@pytest.mark.parametrize("clave", [None, "", "invalida", str(uuid1())])
def test_clave_obligatoria_invalida(cliente_claves, clave):
    res = cliente_claves.get("/obligatoria", headers={} if clave is None else {"X-Idempotency-Key": clave})
    assert res.status_code == 400
    assert res.json()["code"] == "VALIDACION_ESQUEMA"


def test_claves_validas_y_opcional(cliente_claves):
    assert cliente_claves.get("/opcional").json() == {"clave": None}
    for ruta in ("/obligatoria", "/opcional"):
        clave = str(uuid4())
        res = cliente_claves.get(ruta, headers={"X-Idempotency-Key": clave})
        assert res.status_code == 200 and res.json() == {"clave": clave}
    for clave in ("invalida", str(uuid1())):
        assert cliente_claves.get("/opcional", headers={"X-Idempotency-Key": clave}).status_code == 400


def test_hash_canonico_utf8():
    assert _hash_cuerpo({"b": {"z": 2, "a": 1}, "a": "ñ"}) == _hash_cuerpo({"a": "ñ", "b": {"a": 1, "z": 2}})
    assert _hash_cuerpo({"b": 2, "a": "ñ"}) == sha256('{"a":"ñ","b":2}'.encode("utf-8")).digest()


def test_respuesta_http_repetida():
    for repetida in (False, True):
        respuesta = a_json(Respuesta(201, {"id": "uno"}, repetida))
        assert respuesta.status_code == 201 and respuesta.body == b'{"id":"uno"}'
        assert respuesta.headers.get("X-Idempotency-Replayed") == ("true" if repetida else None)


@pytest.fixture
def usuarios():
    if os.getenv("SALVA_TEST_POSTGRES") != "1":
        pytest.skip("Requiere PostgreSQL con 001 y 002")
    ids = [uuid4(), uuid4()]
    with psycopg.connect() as conn:
        for uid in ids:
            conn.execute("""
                INSERT INTO salvabolsa.usuarios(id,email,nombre,telefono,password_hash,rol)
                VALUES (%s,%s,'Prueba','+56912345678','prueba','VECINO')
            """, (uid, f"{uid}@example.invalid"))
    try:
        yield ids
    finally:
        with psycopg.connect() as conn:
            conn.execute("DELETE FROM salvabolsa.idempotencia WHERE usuario_id=ANY(%s)", (ids,))
            conn.execute("DELETE FROM salvabolsa.usuarios WHERE id=ANY(%s)", (ids,))


def test_repeticion_conflicto_y_aislamiento(usuarios):
    llamadas = []
    clave = uuid4()

    def accion():
        llamadas.append(1)
        return 201, {"numero": len(llamadas)}

    with psycopg.connect(row_factory=dict_row) as conn, conn.transaction():
        argumentos = dict(usuario_id=usuarios[0], operacion="prueba", clave=clave,
                          cuerpo={"a": 1, "b": 2}, accion=accion)
        primera = ejecutar(conn, **argumentos)
        repetida = ejecutar(conn, **(argumentos | {"cuerpo": {"b": 2, "a": 1}}))
        assert primera == Respuesta(201, {"numero": 1}, False)
        assert repetida == Respuesta(201, primera.cuerpo, True)
        assert len(llamadas) == 1
        with pytest.raises(ErrorAPI) as error:
            ejecutar(conn, **(argumentos | {"cuerpo": {"a": 2}}))
        assert (error.value.estado, error.value.codigo) == (409, "IDEMPOTENCY_KEY_REUTILIZADA")
        assert not ejecutar(conn, **(argumentos | {"usuario_id": usuarios[1]})).repetida
        assert not ejecutar(conn, **(argumentos | {"operacion": "otra"})).repetida
        assert len(llamadas) == 3


def test_error_revierte_reserva_y_efectos(usuarios):
    with psycopg.connect() as conn, conn.transaction():
        def falla():
            conn.execute("UPDATE salvabolsa.usuarios SET nombre='Cambio' WHERE id=%s", (usuarios[0],))
            raise ErrorAPI(400, "VALIDACION_ESQUEMA", "Prueba")

        argumentos = dict(usuario_id=usuarios[0], operacion="prueba", clave=uuid4(), cuerpo={})
        with pytest.raises(ErrorAPI):
            ejecutar(conn, **argumentos, accion=falla)
        assert conn.execute("SELECT 1 FROM salvabolsa.idempotencia WHERE usuario_id=%s", (usuarios[0],)).fetchone() is None
        assert conn.execute("SELECT nombre FROM salvabolsa.usuarios WHERE id=%s", (usuarios[0],)).fetchone()[0] == "Prueba"
        assert not ejecutar(conn, **argumentos, accion=lambda: (200, {})).repetida


def test_clave_vencida(usuarios):
    with psycopg.connect() as conn, conn.transaction():
        argumentos = dict(usuario_id=usuarios[0], operacion="prueba", clave=uuid4())
        ejecutar(conn, **argumentos, cuerpo={"a": 1}, accion=lambda: (201, {"viejo": True}))
        conn.execute("""
            UPDATE salvabolsa.idempotencia SET creada_at=now()-interval '2 days',
                expira_at=now()-interval '1 day' WHERE usuario_id=%s
        """, (usuarios[0],))
        nueva = ejecutar(conn, **argumentos, cuerpo={"a": 2}, accion=lambda: (202, {"nuevo": True}))
        assert nueva == Respuesta(202, {"nuevo": True}, False)
        def no_ejecutar():
            pytest.fail("La respuesta renovada debe repetirse")
        assert ejecutar(conn, **argumentos, cuerpo={"a": 2}, accion=no_ejecutar).repetida


def test_solicitudes_simultaneas(usuarios):
    primera_dentro, segunda_inicia, liberar = Event(), Event(), Event()
    llamadas = []
    clave = uuid4()

    def solicitar(primera):
        with psycopg.connect() as conn, conn.transaction():
            conn.execute("SET LOCAL statement_timeout='10s'")
            if not primera:
                segunda_inicia.set()

            def accion():
                llamadas.append(1)
                primera_dentro.set()
                assert liberar.wait(5)
                return 201, {"resultado": "creado"}

            return ejecutar(conn, usuario_id=usuarios[0], operacion="simultanea", clave=clave,
                            cuerpo={}, accion=accion)

    with ThreadPoolExecutor(max_workers=2) as pool:
        primera = pool.submit(solicitar, True)
        try:
            assert primera_dentro.wait(5)
            segunda = pool.submit(solicitar, False)
            assert segunda_inicia.wait(5)
            # La segunda solicitud no puede terminar mientras la primera conserva la reserva.
            from concurrent.futures import TimeoutError
            with pytest.raises(TimeoutError):
                segunda.result(timeout=0.2)
        finally:
            liberar.set()
        a, b = primera.result(timeout=10), segunda.result(timeout=10)
    assert llamadas == [1]
    assert a == Respuesta(201, {"resultado": "creado"}, False)
    assert b == Respuesta(201, a.cuerpo, True)
