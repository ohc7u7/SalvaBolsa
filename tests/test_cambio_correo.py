from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from hashlib import sha256
import os
from pathlib import Path
from threading import Barrier
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row
import pytest

from app.integraciones import correo
from app.main import app
from app.servicios import auditoria, correo_cuenta, reloj
from app.servicios.claves import hash_clave
from app.nucleo.errores import ErrorAPI


BASE = "/api/v1/auth/verificacion-email/"
PASSWORD = "Rescate2026"


def confirmar(token):
    return TestClient(app).post(BASE + "confirmar", json={"token": token})


@pytest.fixture
def simulada(monkeypatch):
    conn = MagicMock()
    conn.__enter__.return_value = conn
    conn.__exit__.return_value = False
    monkeypatch.setattr(psycopg, "connect", lambda **kwargs: conn)
    instante = datetime.now(reloj.SANTIAGO)
    monkeypatch.setattr(reloj, "ahora", lambda conn: instante)
    usuario = {"id": uuid4(), "email": "anterior@example.com", "rol": "VECINO",
               "estado": "ACTIVA", "creado_at": instante, "fallos_login": 3}
    return conn, instante, usuario


@pytest.mark.parametrize("rol", ["VECINO", "COMERCIO"])
def test_solicitud_no_confirma_ni_envia(simulada, monkeypatch, rol):
    conn, instante, usuario = simulada
    usuario["rol"] = rol
    conn.execute.return_value.fetchone.side_effect = [usuario, None, usuario]
    enviar = MagicMock()
    monkeypatch.setattr(correo, "enviar", enviar)
    envio = correo_cuenta.solicitar_cambio_correo(conn, usuario["id"], "NUEVO@example.com")
    assert envio.destinatario == "nuevo@example.com"
    assert envio.proposito == "CAMBIAR_EMAIL"
    conn.commit.assert_not_called()
    conn.__exit__.assert_not_called()
    enviar.assert_not_called()
    llamadas = conn.execute.call_args_list
    insercion = next(c.args[1] for c in llamadas if "INSERT INTO salvabolsa.tokens_cuenta" in c.args[0])
    assert insercion[2] == sha256(envio.token.encode()).digest()
    assert insercion[5] - insercion[4] == timedelta(hours=24)
    audit = next(c.args[1] for c in llamadas if "INSERT INTO salvabolsa.auditoria" in c.args[0])
    assert audit[:2] == (rol, "CAMBIO_CORREO_SOLICITADO")
    assert audit[4] == usuario["id"] and audit[5:7] == (None, None)
    assert envio.token not in str(llamadas) and envio.token not in repr(envio)
    assert not any("UPDATE salvabolsa.usuarios" in c.args[0] for c in llamadas)


@pytest.mark.parametrize("estado", [None, "PENDIENTE", "BLOQUEADA", "ELIMINADA"])
def test_solicitud_cuenta_no_activa(simulada, estado):
    conn, _, usuario = simulada
    conn.execute.return_value.fetchone.return_value = usuario | {"estado": estado} if estado else None
    with pytest.raises(ErrorAPI) as error:
        correo_cuenta.solicitar_cambio_correo(conn, usuario["id"], "nuevo@example.com")
    assert (error.value.estado, error.value.codigo) == (404, "RECURSO_NO_ENCONTRADO")


@pytest.mark.parametrize("mismo,estado,codigo", [(True, 400, "VALIDACION_ESQUEMA"),
                                                (False, 409, "EMAIL_YA_REGISTRADO")])
def test_solicitud_correo_rechazado(simulada, mismo, estado, codigo):
    conn, _, usuario = simulada
    conn.execute.return_value.fetchone.side_effect = [usuario, {"id": uuid4()}]
    with pytest.raises(ErrorAPI) as error:
        correo_cuenta.solicitar_cambio_correo(conn, usuario["id"],
                                            usuario["email"].upper() if mismo else "ocupado@example.com")
    assert (error.value.estado, error.value.codigo) == (estado, codigo)
    assert not any("INSERT" in c.args[0] for c in conn.execute.call_args_list)


def preparar_confirmacion(simulada, **cambios):
    conn, instante, usuario = simulada
    fila = {"id": uuid4(), "proposito": "CAMBIAR_EMAIL", "email_destino": "nuevo@example.com",
            "consumido_at": None, "expira_at": instante + timedelta(hours=24)} | cambios
    conn.execute.return_value.fetchone.side_effect = [
        {"usuario_id": usuario["id"], "proposito": "CAMBIAR_EMAIL"}, usuario, fila, None]
    return conn, usuario


def test_confirmacion_no_cambia_fallos_estado_ni_sesiones(simulada):
    conn, usuario = preparar_confirmacion(simulada)
    res = confirmar("vrf_" + "x" * 43)
    assert res.status_code == 200 and res.json()["email"] == "nuevo@example.com"
    assert res.json()["estado"] == "ACTIVA"
    llamadas = conn.execute.call_args_list
    actualizacion = [c for c in llamadas if "UPDATE salvabolsa.usuarios" in c.args[0]]
    assert len(actualizacion) == 1 and "SET email=%s WHERE id=%s" in actualizacion[0].args[0]
    assert not any("sesiones" in c.args[0] for c in llamadas)
    audit = next(c.args[1] for c in llamadas if "INSERT INTO salvabolsa.auditoria" in c.args[0])
    assert audit[:2] == ("VECINO", "CAMBIO_CORREO_CONFIRMADO") and audit[5:7] == (None, None)
    assert "nuevo@example.com" not in str(audit)


@pytest.mark.parametrize("caso,estado,codigo", [("ausente", 404, "RECURSO_NO_ENCONTRADO"),
    ("ocupado", 409, "EMAIL_YA_REGISTRADO"), ("usado", 409, "ENLACE_YA_USADO"),
    ("vencido", 422, "ENLACE_EXPIRADO"), ("inactiva", 404, "RECURSO_NO_ENCONTRADO")])
def test_confirmacion_rechazada(simulada, caso, estado, codigo):
    conn, instante, usuario = simulada
    if caso == "inactiva":
        usuario["estado"] = "BLOQUEADA"
    preparar_confirmacion(simulada, consumido_at=instante if caso == "usado" else None,
                          expira_at=instante if caso == "vencido" else instante + timedelta(hours=1))
    if caso == "ausente":
        conn.execute.return_value.fetchone.side_effect = [None]
    if caso == "ocupado":
        conn.execute.return_value.fetchone.side_effect = [
            {"usuario_id": usuario["id"], "proposito": "CAMBIAR_EMAIL"}, usuario,
            {"proposito": "CAMBIAR_EMAIL", "consumido_at": None, "expira_at": instante + timedelta(hours=1),
             "email_destino": "ocupado@example.com"}, {"id": uuid4()}]
    res = confirmar("vrf_" + "x" * 43)
    assert (res.status_code, res.json()["code"]) == (estado, codigo)
    assert not any("UPDATE" in c.args[0] and "FOR UPDATE" not in c.args[0] for c in conn.execute.call_args_list)


@pytest.mark.parametrize("restriccion", ["uq_usuarios_email", "otra"])
def test_conflicto_unicidad_revierte(simulada, restriccion):
    conn, _ = preparar_confirmacion(simulada)

    class Duplicado(psycopg.errors.UniqueViolation):
        @property
        def diag(self):
            return type("Diagnostico", (), {"constraint_name": restriccion})()

    original = conn.execute.return_value
    def ejecutar(sql, params):
        if "UPDATE salvabolsa.usuarios" in sql:
            raise Duplicado()
        return original
    conn.execute.side_effect = ejecutar
    if restriccion == "uq_usuarios_email":
        res = confirmar("vrf_" + "x" * 43)
        assert (res.status_code, res.json()["code"]) == (409, "EMAIL_YA_REGISTRADO")
    else:
        with pytest.raises(Duplicado):
            confirmar("vrf_" + "x" * 43)
    assert conn.__exit__.call_args.args[0] is Duplicado
    assert not any("SET consumido_at" in c.args[0] for c in conn.execute.call_args_list)


@pytest.mark.parametrize("ruta,datos", [("confirmar", {"token": "vrf_" + "x" * 43}),
                                      ("reenviar", {"email": "nuevo@example.com"})])
def test_401_y_400_sin_base(monkeypatch, ruta, datos):
    monkeypatch.setattr(psycopg, "connect", MagicMock(side_effect=AssertionError("No conectar")))
    cliente = TestClient(app)
    assert cliente.post(BASE + ruta, json=datos, headers={"Authorization": "Basic invalida"}).status_code == 401
    assert cliente.post(BASE + ruta, json={}).status_code == 400


def test_reenvio_despues_commit(simulada, monkeypatch):
    conn, _, usuario = simulada
    conn.execute.return_value.fetchone.side_effect = [None, usuario, {"id": uuid4()}, usuario]
    conn.execute.return_value.fetchall.return_value = [{"usuario_id": usuario["id"]}]
    def enviar(destinatario, asunto, texto):
        conn.__exit__.assert_called_once_with(None, None, None)
        assert destinatario == "nuevo@example.com"
    envio = MagicMock(side_effect=enviar)
    monkeypatch.setattr(correo, "enviar", envio)
    res = TestClient(app).post(BASE + "reenviar", json={"email": "NUEVO@example.com"})
    assert res.status_code == 202
    envio.assert_called_once()


def test_fallo_auditoria_revierte_confirmacion(simulada, monkeypatch):
    conn, _ = preparar_confirmacion(simulada)
    monkeypatch.setattr(auditoria, "registrar", MagicMock(side_effect=RuntimeError("Fallo de escritura")))
    with pytest.raises(RuntimeError):
        confirmar("vrf_" + "x" * 43)
    assert conn.__exit__.call_args.args[0] is RuntimeError


def test_reenvio_revalida_token_despues_del_bloqueo(simulada, monkeypatch):
    conn, _, usuario = simulada
    conn.execute.return_value.fetchone.side_effect = [None, usuario, None]
    conn.execute.return_value.fetchall.return_value = [{"usuario_id": usuario["id"]}]
    emitir = MagicMock()
    monkeypatch.setattr(correo_cuenta, "emitir_token", emitir)
    assert TestClient(app).post(BASE + "reenviar", json={"email": "nuevo@example.com"}).status_code == 202
    emitir.assert_not_called()


@pytest.fixture
def cuentas(monkeypatch, firmar_sesion_real):
    if os.getenv("SALVA_TEST_POSTGRES") != "1":
        pytest.skip("Requiere PostgreSQL: SALVA_TEST_POSTGRES=1")
    # Esquema aislado: permite limpiar auditoría inmutable sin alterar sus triggers.
    conectar = psycopg.connect
    esquema = "t5_" + uuid4().hex
    sql = (Path(__file__).parents[1] / "db/SalvaBolsa_PostgreSQL.sql").read_text(encoding="utf-8")
    with conectar() as conn:
        conn.execute(sql.replace("salvabolsa", esquema))

    class Conexion:
        def __init__(self, **kwargs):
            self.conn = conectar(**kwargs)

        def execute(self, sql, params=None):
            return self.conn.execute(sql.replace("salvabolsa.", esquema + "."), params)

        def __getattr__(self, nombre):
            return getattr(self.conn, nombre)

        def __enter__(self):
            self.conn.__enter__()
            return self

        def __exit__(self, *args):
            return self.conn.__exit__(*args)

    monkeypatch.setattr(psycopg, "connect", Conexion)
    enviados = []
    def enviar(destinatario, asunto, texto):
        token = parse_qs(urlparse(texto.splitlines()[-1]).query)["token"][0]
        with psycopg.connect(row_factory=dict_row) as conn:
            assert conn.execute("SELECT id FROM salvabolsa.tokens_cuenta WHERE token_hash=%s",
                                (sha256(token.encode()).digest(),)).fetchone()
        enviados.append((destinatario, token))
    monkeypatch.setattr(correo, "enviar", enviar)
    filas = []
    try:
        with psycopg.connect(row_factory=dict_row) as conn:
            for _ in range(2):
                uid = uuid4()
                email = f"{uid}@example.com"
                conn.execute("""INSERT INTO salvabolsa.usuarios
                    (id,email,nombre,telefono,password_hash,rol,estado,fallos_login)
                    VALUES (%s,%s,'Prueba','+56912345678',%s,'VECINO','ACTIVA',3)""",
                             (uid, email, hash_clave(PASSWORD)))
                conn.execute("""INSERT INTO salvabolsa.vecinos(id,comuna,barrio,recordatorio_id)
                    SELECT %s,'Temuco','Centro',id FROM salvabolsa.opciones_recordatorio WHERE minutos=30""", (uid,))
                for canal in ("EMAIL", "PUSH"):
                    conn.execute("""INSERT INTO salvabolsa.preferencias_canal
                        (usuario_id,canal,habilitado) VALUES (%s,%s,true)""", (uid, canal))
                filas.append({"id": uid, "email": email})
        yield filas, enviados
    finally:
        from psycopg import sql as composicion
        with conectar() as conn:
            conn.execute(composicion.SQL("DROP SCHEMA {} CASCADE").format(composicion.Identifier(esquema)))


def solicitar(cuenta, destino):
    with psycopg.connect(row_factory=dict_row) as conn:
        return correo_cuenta.solicitar_cambio_correo(conn, cuenta["id"], destino)


def leer(cuenta):
    with psycopg.connect(row_factory=dict_row) as conn:
        return conn.execute("SELECT * FROM salvabolsa.usuarios WHERE id=%s", (cuenta["id"],)).fetchone()


def test_login_perfil_y_sesiones(cuentas):
    (cuenta, _), _ = cuentas
    cliente = TestClient(app)
    def login(email):
        return cliente.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    destino = "nuevo@example.com"
    enviados = cuentas[1]
    assert leer(cuenta)["fallos_login"] == 3
    sesion = login(cuenta["email"])
    assert sesion.status_code == 200 and login(destino).status_code == 401
    headers = {"Authorization": "Bearer " + sesion.json()["accessToken"]}
    cambio = cliente.patch("/api/v1/vecinos/me", headers=headers, json={"email": destino.upper()})
    assert cambio.status_code == 200, cambio.text
    assert cambio.json()["email"] == cuenta["email"]
    assert enviados[-1][0] == destino
    assert cliente.get("/api/v1/vecinos/me", headers=headers).json()["emailPendienteVerificacion"] == destino
    assert confirmar(enviados[-1][1]).status_code == 200
    perfil = cliente.get("/api/v1/vecinos/me", headers=headers)
    assert perfil.status_code == 200 and perfil.json()["email"] == destino
    assert "emailPendienteVerificacion" not in perfil.json()
    assert login(cuenta["email"]).status_code == 401 and login(destino).status_code == 200


def test_ultima_solicitud_y_reenvio(cuentas):
    (cuenta, _), enviados = cuentas
    primero = solicitar(cuenta, "primero@example.com")
    ultimo = solicitar(cuenta, "ultimo@example.com")
    assert confirmar(primero.token).json()["code"] == "ENLACE_YA_USADO"
    cliente = TestClient(app)
    respuesta = cliente.post(BASE + "reenviar", json={"email": ultimo.destinatario.upper()})
    assert respuesta.status_code == 202
    assert cliente.post(BASE + "reenviar", json={"email": "nadie@example.com"}).json() == respuesta.json()
    assert len(enviados) == 1 and enviados[0][0] == ultimo.destinatario
    assert confirmar(ultimo.token).status_code == 409
    assert confirmar(enviados[0][1]).status_code == 200


def test_ocupado_al_pedir_y_al_confirmar(cuentas):
    (cuenta, otra), _ = cuentas
    with pytest.raises(ErrorAPI) as error:
        solicitar(cuenta, otra["email"])
    assert error.value.codigo == "EMAIL_YA_REGISTRADO"
    envio = solicitar(cuenta, "disputado@example.com")
    with psycopg.connect(row_factory=dict_row) as conn:
        conn.execute("UPDATE salvabolsa.usuarios SET email=%s WHERE id=%s", (envio.destinatario, otra["id"]))
    assert confirmar(envio.token).json()["code"] == "EMAIL_YA_REGISTRADO"
    with psycopg.connect(row_factory=dict_row) as conn:
        token = conn.execute("SELECT consumido_at FROM salvabolsa.tokens_cuenta WHERE token_hash=%s",
                             (sha256(envio.token.encode()).digest(),)).fetchone()
        assert token["consumido_at"] is None
        conn.execute("UPDATE salvabolsa.usuarios SET email=%s WHERE id=%s", (otra["email"], otra["id"]))
    assert confirmar(envio.token).status_code == 200
    assert leer(cuenta)["fallos_login"] == 3


@pytest.mark.parametrize("dos_usuarios", [False, True])
def test_confirmaciones_simultaneas(cuentas, dos_usuarios, monkeypatch):
    (cuenta, otra), _ = cuentas
    primero = solicitar(cuenta, "compartido@example.com")
    segundo = solicitar(otra, primero.destinatario) if dos_usuarios else primero
    barrera = Barrier(2)
    if dos_usuarios:
        # Ambos pasan la consulta antes de UPDATE: fuerza la carrera de unicidad.
        original = correo_cuenta._correo_libre
        def libre(*args):
            original(*args)
            barrera.wait(timeout=10)
        monkeypatch.setattr(correo_cuenta, "_correo_libre", libre)
    def accion(envio):
        if not dos_usuarios:
            barrera.wait(timeout=10)
        return confirmar(envio.token)
    with ThreadPoolExecutor(max_workers=2) as executor:
        futuros = [executor.submit(accion, envio) for envio in (primero, segundo)]
        resultados = [f.result(timeout=30) for f in futuros]
    assert sorted(r.status_code for r in resultados) == [200, 409]
    perdedor = next(r for r in resultados if r.status_code == 409)
    assert perdedor.json()["code"] == ("EMAIL_YA_REGISTRADO" if dos_usuarios else "ENLACE_YA_USADO")
    with psycopg.connect(row_factory=dict_row) as conn:
        pendientes = conn.execute("SELECT id FROM salvabolsa.tokens_cuenta WHERE consumido_at IS NULL").fetchall()
        assert len(pendientes) == int(dos_usuarios)


def test_rollback_no_deja_token_auditoria_ni_envio(cuentas):
    (cuenta, _), enviados = cuentas
    with pytest.raises(RuntimeError):
        with psycopg.connect(row_factory=dict_row) as conn:
            correo_cuenta.solicitar_cambio_correo(conn, cuenta["id"], "rollback@example.com")
            raise RuntimeError("Revertir operación del llamador")
    with psycopg.connect(row_factory=dict_row) as conn:
        assert conn.execute("SELECT id FROM salvabolsa.tokens_cuenta").fetchall() == []
        assert conn.execute("SELECT id FROM salvabolsa.auditoria").fetchall() == []
    assert enviados == [] and leer(cuenta)["email"] == cuenta["email"]


def test_vencido_y_mismo_correo(cuentas, monkeypatch):
    (cuenta, _), enviados = cuentas
    with pytest.raises(ErrorAPI) as error:
        solicitar(cuenta, cuenta["email"].upper())
    assert error.value.estado == 400
    envio = solicitar(cuenta, "vence@example.com")
    with psycopg.connect(row_factory=dict_row) as conn:
        conn.execute("""UPDATE salvabolsa.tokens_cuenta SET creado_at=clock_timestamp()-interval '25 hours',
            expira_at=clock_timestamp()-interval '1 hour' WHERE usuario_id=%s""", (cuenta["id"],))
    assert confirmar(envio.token).json()["code"] == "ENLACE_EXPIRADO"
    assert TestClient(app).post(BASE + "reenviar", json={"email": envio.destinatario}).status_code == 202
    assert enviados == []
