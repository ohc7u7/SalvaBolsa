from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
import os
from pathlib import Path
from threading import Barrier
from unittest.mock import MagicMock
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.integraciones import correo, geocodificacion
from app.servicios import geo, registro_comercio, reloj

BASE = "/api/v1/auth/registro/comercio"
AHORA = datetime(2026, 12, 4, 18, tzinfo=reloj.SANTIAGO)
DATOS = {
    "responsable": {"nombre": "Responsable", "email": "local@example.com",
                    "telefono": "+56912345678", "password": "Comercio2026"},
    "rutComercial": "10000013-k",
    "credencialHabilitante": {"tipo": "PATENTE_COMERCIAL", "numero": "123456"},
    "local": {"nombreComercial": "Panadería", "direccion": "Alemania 123",
              "comuna": "TEMUCO", "telefonoContacto": "+56912345678", "horaCierre": "21:00",
              "horarioHabitualRetiro": {"inicio": "19:00", "fin": "21:00"}},
    "aceptaTerminos": True,
}


def datos(**cambios):
    cuerpo = deepcopy(DATOS)
    for campo, valor in cambios.items():
        partes = campo.split(".")
        nodo = cuerpo
        for parte in partes[:-1]:
            nodo = nodo[parte]
        nodo[partes[-1]] = valor
    return cuerpo


def post(cuerpo=None, **kwargs):
    return TestClient(app).post(BASE, json=DATOS if cuerpo is None else cuerpo, **kwargs)


@pytest.fixture
def sin_base(monkeypatch):
    monkeypatch.setattr(psycopg, "connect", MagicMock(side_effect=AssertionError("Conexión no esperada")))


@pytest.fixture
def simulada(monkeypatch):
    lectura, escritura = MagicMock(), MagicMock()
    for conn in (lectura, escritura):
        conn.__enter__.return_value = conn
        conn.__exit__.return_value = False
    estado = {"politica": {"regla_credencial_comercial": "^[0-9]{4,10}$"}, "rut": None}
    def consultar(query, params=None):
        resultado = MagicMock()
        if "politicas_negocio" in query:
            resultado.fetchone.return_value = estado["politica"]
        elif "SELECT id FROM salvabolsa.comercios" in query:
            resultado.fetchone.return_value = estado["rut"]
        elif "INSERT INTO salvabolsa.usuarios" in query:
            resultado.fetchone.return_value = {"id": uuid4(), "creado_at": AHORA}
        elif "INSERT INTO salvabolsa.comercios" in query:
            resultado.fetchone.return_value = {"id": uuid4()}
        return resultado
    lectura.execute.side_effect = escritura.execute.side_effect = consultar
    conectar = MagicMock(side_effect=lambda **kw: lectura if kw.get("autocommit") else escritura)
    monkeypatch.setattr(psycopg, "connect", conectar)
    monkeypatch.setattr(reloj, "ahora", lambda conn: AHORA)
    monkeypatch.setenv("SALVABOLSA_GEOCODIFICACION", "simulador")
    monkeypatch.setattr(correo, "enviar", MagicMock())
    return lectura, escritura, estado, conectar


@pytest.mark.parametrize("campo,valor", [
    ("extra", 1), ("responsable.extra", 1), ("credencialHabilitante.extra", 1),
    ("local.extra", 1), ("local.horarioHabitualRetiro.extra", 1),
    ("responsable.nombre", "x" * 81), ("responsable.email", "malo"),
    ("responsable.telefono", "+569123"), ("responsable.password", 123),
    ("rutComercial", "10.000.013-K"), ("rutComercial", "malo"),
    ("credencialHabilitante.tipo", "OTRA"), ("credencialHabilitante.numero", 1234),
    ("local.nombreComercial", "x" * 81), ("local.direccion", "x" * 161),
    ("local.comuna", 4), ("local.telefonoContacto", "123"),
    ("local.horaCierre", "24:00"), ("local.horarioHabitualRetiro.inicio", "9:00"),
    ("local.horarioHabitualRetiro.fin", "21:60"), ("aceptaTerminos", "true"),
])
def test_forma_antes_de_reglas(campo, valor, sin_base):
    respuesta = post(datos(**{campo: valor, "aceptaTerminos": False} if campo != "aceptaTerminos" else {campo: valor}))
    assert (respuesta.status_code, respuesta.json()["code"]) == (400, "VALIDACION_ESQUEMA")


@pytest.mark.parametrize("ruta", ["", "responsable", "credencialHabilitante", "local", "local.horarioHabitualRetiro"])
def test_obligatorios(ruta, sin_base):
    original = datos()
    nodo = original
    for parte in ruta.split(".") if ruta else []:
        nodo = nodo[parte]
    for campo in list(nodo):
        valor = nodo.pop(campo)
        assert post(original).status_code == 400
        nodo[campo] = valor


@pytest.mark.parametrize("cambios,codigo", [
    ({"aceptaTerminos": False, "responsable.password": "x", "rutComercial": "10000013-1"}, "TERMINOS_NO_ACEPTADOS"),
    *[({"responsable.password": clave, "rutComercial": "10000013-1"}, "PASSWORD_NO_CUMPLE")
      for clave in ("Ab12345", "A1" * 37, "abcdefgh", "12345678", "ñ1234567")],
    ({"rutComercial": "10000013-1", "credencialHabilitante.numero": "x"}, "RUT_INVALIDO"),
])
def test_reglas_sin_conexion(cambios, codigo, sin_base, caplog):
    respuesta = post(datos(**cambios))
    assert (respuesta.status_code, respuesta.json()["code"]) == (422, codigo)
    if codigo == "PASSWORD_NO_CUMPLE":
        assert respuesta.json()["details"][0]["valor"] == "********"
        assert cambios["responsable.password"] not in respuesta.text + caplog.text


@pytest.mark.parametrize("cambios,codigo", [
    ({"credencialHabilitante.numero": "123456\n", "local.horarioHabitualRetiro.inicio": "22:00"}, "CREDENCIAL_HABILITANTE_INVALIDA"),
    ({"local.horarioHabitualRetiro.inicio": "22:00", "local.horarioHabitualRetiro.fin": "22:00", "local.comuna": "OTRA"}, "VENTANA_INVALIDA"),
    ({"local.horarioHabitualRetiro.inicio": "22:00"}, "VENTANA_INVALIDA"),
    ({"local.horarioHabitualRetiro.fin": "21:01", "local.comuna": "OTRA"}, "HORARIO_POSTERIOR_AL_CIERRE"),
    ({"local.comuna": "OTRA", "local.direccion": "Inexistente"}, "FUERA_DE_ZONA_PILOTO"),
    ({"local.direccion": "Calle Inexistente 0000"}, "DIRECCION_NO_ENCONTRADA"),
    ({"local.direccion": "Lautaro 123"}, "FUERA_DE_ZONA_PILOTO"),
    ({"local.direccion": "Padre Las Casas 123"}, "FUERA_DE_ZONA_PILOTO"),
])
def test_reglas_antes_de_escrituras(simulada, cambios, codigo):
    lectura, escritura, _, _ = simulada
    respuesta = post(datos(**cambios))
    assert (respuesta.status_code, respuesta.json()["code"]) == (422, codigo)
    escritura.execute.assert_not_called()
    assert "^[0-9]" not in respuesta.text


@pytest.mark.parametrize("modo", ["sin_configurar", "fallo", "fuera"])
def test_geocodificador(simulada, monkeypatch, modo):
    if modo == "sin_configurar":
        monkeypatch.delenv("SALVABOLSA_GEOCODIFICACION")
    else:
        def buscar(*args):
            simulada[0].__exit__.assert_called_once_with(None, None, None)
            simulada[1].__enter__.assert_not_called()
            if modo == "fallo":
                raise geocodificacion.ErrorGeocodificacion("secreto")
            return geocodificacion.Resultado(0, 0, "Temuco")
        monkeypatch.setattr(geocodificacion, "buscar", buscar)
    respuesta = post()
    assert respuesta.status_code == (422 if modo == "fuera" else 500)
    assert respuesta.json()["code"] == ("FUERA_DE_ZONA_PILOTO" if modo == "fuera" else "ERROR_INTERNO")
    assert "secreto" not in respuesta.text
    simulada[1].execute.assert_not_called()


def test_politica_ausente_404(simulada):
    simulada[2]["politica"] = None
    assert post().status_code == 404
    simulada[1].execute.assert_not_called()


def test_regla_configurable_y_no_expuesta(simulada):
    simulada[2]["politica"] = {"regla_credencial_comercial": "ABC[0-9]{2}"}
    respuesta = post()
    assert respuesta.status_code == 422 and "ABC" not in respuesta.text
    assert post(datos(**{"credencialHabilitante.numero": "ABC12"})).status_code == 201


@pytest.mark.parametrize("header", ["Basic secreto", "Bearer falso", "Bearer", ""])
def test_token_invalido_401(header, firmar_sesion_real, sin_base):
    assert post(headers={"Authorization": header}).status_code == 401


def test_sesion_iniciada_403(firmar, sin_base):
    respuesta = post(headers=firmar(uuid4(), rol="VECINO"))
    assert (respuesta.status_code, respuesta.json()["code"]) == (403, "SESION_YA_INICIADA")


def test_feliz_cierre_igual_correo_fallido_y_auditoria(simulada, monkeypatch, caplog):
    conn = simulada[1]
    def enviar(*args):
        conn.__exit__.assert_called_once_with(None, None, None)
        raise RuntimeError(DATOS["responsable"]["password"])
    monkeypatch.setattr(correo, "enviar", enviar)
    respuesta = post()
    assert respuesta.status_code == 201
    assert respuesta.json()["estado"] == "ACTIVA"
    assert respuesta.json()["rol"] == "COMERCIANTE"
    llamadas = conn.execute.call_args_list
    comercio = next(c for c in llamadas if "INSERT INTO salvabolsa.comercios" in c.args[0])
    assert comercio.args[1][1] == "10000013-K"
    assert comercio.args[1][-1] == comercio.args[1][-3]
    auditoria = next(c for c in llamadas if "INSERT INTO salvabolsa.auditoria" in c.args[0])
    assert auditoria.args[1][6].obj == {"estado": "ACTIVA"}
    assert DATOS["responsable"]["password"] not in str(llamadas) + caplog.text + respuesta.text


@pytest.mark.parametrize("constraint,rut_existente,codigo", [
    ("uq_usuarios_email", False, "EMAIL_YA_REGISTRADO"),
    ("uq_usuarios_email", True, "RUT_YA_REGISTRADO"),
    ("uq_comercios_rut", False, "RUT_YA_REGISTRADO"),
])
def test_conflictos_unique(simulada, constraint, rut_existente, codigo):
    conn = simulada[1]
    anterior = conn.execute.side_effect
    class Duplicado(psycopg.errors.UniqueViolation):
        @property
        def diag(self):
            return type("Diagnostico", (), {"constraint_name": constraint})()
    def ejecutar(query, params=None):
        if "INSERT INTO salvabolsa.usuarios" in query:
            if rut_existente:
                simulada[2]["rut"] = {"id": uuid4()}
            raise Duplicado()
        return anterior(query, params)
    conn.execute.side_effect = ejecutar
    respuesta = post()
    assert (respuesta.status_code, respuesta.json()["code"]) == (409, codigo)
    assert respuesta.json()["details"]
    correo.enviar.assert_not_called()


@pytest.mark.parametrize("tabla", ["usuarios", "comercios", "preferencias_canal", "consentimientos", "auditoria"])
def test_error_sale_de_transaccion_sin_correo(simulada, tabla):
    conn = simulada[1]
    anterior = conn.execute.side_effect
    def ejecutar(query, params=None):
        if "INSERT INTO salvabolsa." + tabla in query:
            raise RuntimeError("fallo")
        return anterior(query, params)
    conn.execute.side_effect = ejecutar
    with pytest.raises(RuntimeError):
        post()
    assert conn.__exit__.call_args.args[0] is RuntimeError
    correo.enviar.assert_not_called()


@pytest.mark.parametrize("comuna", list(geo.COMUNAS))
def test_simulador_determinista_y_cercano(monkeypatch, comuna):
    monkeypatch.setenv("SALVABOLSA_GEOCODIFICACION", "simulador")
    for direccion in ("Alemania 123", "Centro 456", "Norte 999"):
        resultado = geocodificacion.buscar(direccion, comuna)
        assert resultado == geocodificacion.buscar(direccion, comuna)
        assert resultado.comuna == geo.comuna_bd(comuna)
        assert geo.distancia_metros(resultado.lat, resultado.lng, *geo.COMUNAS[comuna]["centro"]) < 1000


@pytest.fixture
def postgres(monkeypatch, firmar_sesion_real):
    if os.getenv("SALVA_TEST_POSTGRES") != "1":
        pytest.skip("Requiere PostgreSQL: SALVA_TEST_POSTGRES=1")
    esquema = "t7_" + uuid4().hex
    conectar_real = psycopg.connect
    estado = {"fallar_en": None, "inserts": 0}
    class CursorPrueba(psycopg.Cursor):
        def execute(self, query, params=None, **kwargs):
            if isinstance(query, str):
                if query.lstrip().startswith("INSERT INTO salvabolsa."):
                    estado["inserts"] += 1
                    if estado["inserts"] == estado["fallar_en"]:
                        raise RuntimeError("fallo de escritura")
                query = query.replace("salvabolsa.", esquema + ".")
            return super().execute(query, params, **kwargs)
    def conectar(**kwargs):
        return conectar_real(**(dict(row_factory=dict_row, cursor_factory=CursorPrueba,
                                    options="-c statement_timeout=10000") | kwargs))
    try:
        with conectar_real(autocommit=True) as conn:
            for archivo in ("db/SalvaBolsa_PostgreSQL.sql", "migrations/001_fechas_plantillas.sql",
                            "migrations/002_idempotencia.sql"):
                conn.execute(Path(archivo).read_text(encoding="utf-8").replace("salvabolsa", esquema))
        monkeypatch.setattr(psycopg, "connect", conectar)
        monkeypatch.setattr(reloj, "ahora", lambda conn: AHORA)
        import jwt
        class FechaJWT(datetime):
            @classmethod
            def now(cls, tz=None):
                return AHORA.astimezone(tz)
        monkeypatch.setattr(jwt.api_jwt, "datetime", FechaJWT)
        monkeypatch.setenv("SALVABOLSA_GEOCODIFICACION", "simulador")
        monkeypatch.setattr(correo, "enviar", MagicMock())
        yield conectar, estado
    finally:
        with conectar_real(autocommit=True) as conn:
            conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(esquema)))


def test_postgres_feliz_login_y_publicacion(postgres, monkeypatch, caplog):
    conectar, _ = postgres
    def enviar(destinatario, *args):
        with conectar() as conn:
            assert conn.execute("SELECT id FROM salvabolsa.usuarios WHERE email=%s", (destinatario,)).fetchone()
        raise RuntimeError(DATOS["responsable"]["password"])
    monkeypatch.setattr(correo, "enviar", enviar)
    alta = post(datos(**{"responsable.email": "LOCAL@example.com"}))
    assert alta.status_code == 201, alta.text
    with conectar() as conn:
        cuenta = conn.execute("SELECT * FROM salvabolsa.usuarios").fetchone()
        assert cuenta["rol"] == "COMERCIO" and cuenta["estado"] == "ACTIVA"
        assert cuenta["email"] == "local@example.com"
        assert cuenta["password_hash"].startswith("$argon2id$")
        assert conn.execute("SELECT rut FROM salvabolsa.comercios").fetchone()["rut"] == "10000013-K"
        assert {r["canal"] for r in conn.execute("SELECT canal FROM salvabolsa.preferencias_canal WHERE habilitado")} == {"EMAIL", "PUSH"}
        assert {r["tipo"] for r in conn.execute("SELECT tipo FROM salvabolsa.consentimientos")} == {"TERMINOS", "PRIVACIDAD"}
        assert conn.execute("SELECT despues FROM salvabolsa.auditoria").fetchone()["despues"] == {"estado": "ACTIVA"}
    cliente = TestClient(app)
    login = cliente.post("/api/v1/auth/login", json={k: DATOS["responsable"][k] for k in ("email", "password")})
    assert login.status_code == 200, login.text
    headers = {"Authorization": "Bearer " + login.json()["accessToken"]}
    assert post(headers=headers).status_code == 403
    plantilla = cliente.post("/api/v1/comercios/me/plantillas", headers=headers, json={
        "nombre": "Bolsa", "categoria": "PANADERIA_PASTELERIA", "descripcionContenido": "Pan",
        "alergenos": ["GLUTEN"], "valorReferencia": 9500})
    assert plantilla.status_code == 201, plantilla.text
    publicacion = cliente.post("/api/v1/comercios/me/publicaciones", headers=headers, json={
        "plantillaId": plantilla.json()["plantillaId"], "cantidad": 3, "valorMinimoGarantizado": 9500,
        "precioRemate": 2990, "ventanaInicio": AHORA.replace(hour=19).isoformat(),
        "ventanaFin": AHORA.replace(hour=21).isoformat(), "declaracionSanitaria": True})
    assert publicacion.status_code == 201, publicacion.text
    with conectar() as conn:
        assert conn.execute("SELECT count(*) AS n FROM salvabolsa.bolsas").fetchone()["n"] == 3
    assert DATOS["responsable"]["password"] not in caplog.text


@pytest.mark.parametrize("cambio,codigo", [
    ({}, "RUT_YA_REGISTRADO"),
    ({"responsable.email": "otro@example.com"}, "RUT_YA_REGISTRADO"),
    ({"rutComercial": "10000004-0"}, "EMAIL_YA_REGISTRADO"),
])
def test_postgres_duplicados_simultaneos(postgres, cambio, codigo):
    barrera = Barrier(2)
    def registrar(cuerpo):
        barrera.wait(timeout=10)
        return post(cuerpo)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futuros = [pool.submit(registrar, cuerpo) for cuerpo in (datos(), datos(**cambio))]
        respuestas = [f.result(timeout=30) for f in futuros]
    assert sorted(r.status_code for r in respuestas) == [201, 409]
    assert next(r for r in respuestas if r.status_code == 409).json()["code"] == codigo
    with postgres[0]() as conn:
        for tabla in ("usuarios", "comercios", "auditoria"):
            assert conn.execute(f"SELECT count(*) AS n FROM salvabolsa.{tabla}").fetchone()["n"] == 1
    assert correo.enviar.call_count == 1


@pytest.mark.parametrize("paso", range(1, 8))
def test_postgres_fallo_en_cada_escritura_revierte_todo(postgres, paso):
    conectar, estado = postgres
    estado["fallar_en"] = paso
    with pytest.raises(RuntimeError, match="fallo de escritura"):
        post()
    with conectar() as conn:
        for tabla in ("usuarios", "comercios", "preferencias_canal", "consentimientos", "auditoria"):
            assert conn.execute(f"SELECT count(*) AS n FROM salvabolsa.{tabla}").fetchone()["n"] == 0
    correo.enviar.assert_not_called()


def test_postgres_politica_vigente(postgres):
    with postgres[0]() as conn:
        conn.execute("""INSERT INTO salvabolsa.politicas_negocio (vigente_desde,regla_credencial_comercial)
            VALUES (%s,'ABC[0-9]{2}'), (%s,'FUTURA')""", (AHORA, AHORA.replace(year=2027)))
    assert post().status_code == 422
    assert post(datos(**{"credencialHabilitante.numero": "ABC12"})).status_code == 201


def test_postgres_rut_prioritario_con_correo_de_otra_cuenta(postgres):
    assert post().status_code == 201
    assert post(datos(**{"rutComercial": "10000004-0", "responsable.email": "otro@example.com"})).status_code == 201
    respuesta = post(datos(**{"responsable.email": "otro@example.com"}))
    assert (respuesta.status_code, respuesta.json()["code"]) == (409, "RUT_YA_REGISTRADO")
