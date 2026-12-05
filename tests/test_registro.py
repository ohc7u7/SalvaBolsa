from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from hashlib import sha256
import os
from threading import Barrier
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.integraciones import correo
from app.servicios import correo_cuenta, registro, reloj

BASE = "/api/v1/auth/"
DATOS = {"nombre": "Camila Rojas", "email": "camila@example.com", "telefono": "+56912345678",
         "password": "Rescate2026", "comuna": "TEMUCO", "aceptaTerminos": True}


def post(ruta, datos, **kwargs):
    return TestClient(app).post(BASE + ruta, json=datos, **kwargs)


@pytest.fixture
def sin_base(monkeypatch):
    def prohibida(*args, **kwargs):
        pytest.fail("No debe conectar a PostgreSQL")
    monkeypatch.setattr(psycopg, "connect", prohibida)


@pytest.mark.parametrize("cambio", [
    {"nombre": "A"}, {"nombre": "A" * 81}, {"nombre": 7}, {"email": "incorrecto"},
    {"email": 7}, {"telefono": "+5691234567"}, {"telefono": 123}, {"password": 123},
    {"comuna": 123}, {"aceptaTerminos": "true"}, {"barrio": "x" * 81}, {"barrio": None},
    {"extra": "prohibido"},
])
def test_forma(cambio, sin_base):
    res = post("registro/vecino", DATOS | cambio)
    assert (res.status_code, res.json()["code"]) == (400, "VALIDACION_ESQUEMA")


@pytest.mark.parametrize("campo,valor", [("nombre", "Ana\x00"), ("barrio", "Sur\x00"), ("nombre", "   ")])
def test_rechaza_texto_invalido_en_registro(campo, valor, monkeypatch):
    monkeypatch.setattr(correo, "enviar", MagicMock())
    cliente = TestClient(app, raise_server_exceptions=False)
    datos = DATOS | {"email": f"{uuid4()}@example.com", campo: valor}
    res = cliente.post(BASE + "registro/vecino", json=datos)
    assert res.status_code == 400
    assert res.json()["code"] == "VALIDACION_ESQUEMA"
    assert res.json()["details"][0]["campo"] == campo
    correo.enviar.assert_not_called()


@pytest.mark.parametrize("campo", list(DATOS))
def test_campos_obligatorios(campo, sin_base):
    assert post("registro/vecino", {k: v for k, v in DATOS.items() if k != campo}).status_code == 400


@pytest.mark.parametrize("cambio,codigo", [
    ({"aceptaTerminos": False, "comuna": "OTRA", "password": "x"}, "TERMINOS_NO_ACEPTADOS"),
    ({"comuna": "OTRA", "password": "x"}, "FUERA_DE_ZONA_PILOTO"),
    *[({"password": clave}, "PASSWORD_NO_CUMPLE")
      for clave in ("Ab12345", "A1" * 37, "abcdefgh", "12345678", "ñ1234567")],
])
def test_reglas_en_orden(cambio, codigo, sin_base):
    res = post("registro/vecino", DATOS | cambio)
    assert (res.status_code, res.json()["code"]) == (422, codigo)
    if codigo == "PASSWORD_NO_CUMPLE":
        assert res.json()["details"][0]["valor"] == "********"


RUTAS = [("registro/vecino", DATOS), ("verificacion-email/confirmar", {"token": "vrf_" + "x" * 32}),
         ("verificacion-email/reenviar", {"email": DATOS["email"]})]


@pytest.mark.parametrize("ruta,datos", RUTAS)
@pytest.mark.parametrize("header", ["Basic secreto", "Bearer falso", "Bearer", ""])
def test_401(ruta, datos, header, firmar_sesion_real, sin_base):
    assert post(ruta, datos, headers={"Authorization": header}).status_code == 401


def test_403(firmar, sin_base):
    res = post("registro/vecino", DATOS, headers=firmar(uuid4(), rol="VECINO"))
    assert (res.status_code, res.json()["code"]) == (403, "SESION_YA_INICIADA")


@pytest.mark.parametrize("ruta,datos", [("verificacion-email/confirmar", {"token": "corto"}),
    ("verificacion-email/confirmar", {"token": 123}), ("verificacion-email/confirmar", {}),
    ("verificacion-email/reenviar", {"email": "malo"}), ("verificacion-email/reenviar", {})])
def test_forma_enlaces(ruta, datos, sin_base):
    assert post(ruta, datos).status_code == 400


@pytest.fixture
def simulada(monkeypatch):
    conn = MagicMock()
    conn.__enter__.return_value = conn
    conn.__exit__.return_value = False
    monkeypatch.setattr(psycopg, "connect", lambda **kw: conn)
    instante = datetime.now(reloj.SANTIAGO)
    monkeypatch.setattr(reloj, "ahora", lambda conn: instante)
    return conn, instante


def test_registro_envia_despues_commit_y_audita(simulada, monkeypatch, caplog):
    conn, instante = simulada
    uid = uuid4()
    usuario = {"id": uid, "email": DATOS["email"], "rol": "VECINO", "estado": "PENDIENTE", "creado_at": instante}
    conn.execute.return_value.fetchone.side_effect = [{"id": uuid4()}, usuario, usuario]
    def enviar(destinatario, asunto, texto):
        conn.__exit__.assert_called_once_with(None, None, None)
        assert destinatario == DATOS["email"]
        assert "vrf_" in texto
        raise RuntimeError(texto + destinatario)
    monkeypatch.setattr(correo, "enviar", enviar)
    res = post("registro/vecino", DATOS)
    assert res.status_code == 201
    assert res.json()["estado"] == "PENDIENTE_VERIFICACION"
    assert "vrf_" not in caplog.text and DATOS["email"] not in caplog.text
    insert = next(c for c in conn.execute.call_args_list if "INSERT INTO salvabolsa.auditoria" in c.args[0])
    assert insert.args[1][:2] == ("SISTEMA", "CUENTA_CREADA")
    assert insert.args[1][4] is None
    assert insert.args[1][6].obj == {"estado": "PENDIENTE"}


def test_recordatorio_ausente(simulada):
    conn, _ = simulada
    conn.execute.return_value.fetchone.return_value = None
    assert post("registro/vecino", DATOS).status_code == 404


@pytest.mark.parametrize("estado", [None, "ACTIVA", "BLOQUEADA", "ELIMINADA", "PENDIENTE"])
def test_reenvio_generico_y_commit(simulada, monkeypatch, estado, caplog):
    conn, _ = simulada
    conn.execute.return_value.fetchone.return_value = {"id": uuid4(), "estado": estado} if estado else None
    envio = MagicMock()
    emitir = MagicMock(return_value=envio)
    monkeypatch.setattr(correo_cuenta, "emitir_token", emitir)
    def enviar():
        conn.__exit__.assert_called_once_with(None, None, None)
        raise RuntimeError("vrf_secreto " + DATOS["email"])
    envio.enviar.side_effect = enviar
    res = post("verificacion-email/reenviar", {"email": DATOS["email"].upper()})
    assert res.status_code == 202 and res.json() == {"mensaje": correo_cuenta.MENSAJE_REENVIO}
    assert emitir.call_count == (1 if estado == "PENDIENTE" else 0)
    assert conn.execute.call_args_list[0].args[1] == (DATOS["email"],)
    assert "vrf_secreto" not in caplog.text and DATOS["email"] not in caplog.text


@pytest.mark.parametrize("caso,estado,codigo", [("ausente",404,"RECURSO_NO_ENCONTRADO"),
    ("otro",404,"RECURSO_NO_ENCONTRADO"), ("usado",409,"ENLACE_YA_USADO"),
    ("vencido",422,"ENLACE_EXPIRADO"), ("bien",200,None)])
def test_confirmar(simulada, caso, estado, codigo):
    conn, instante = simulada
    uid = uuid4()
    referencia = {"usuario_id": uid, "proposito": "RESTABLECER_PASSWORD" if caso == "otro" else "VERIFICAR_EMAIL"}
    usuario = {"id": uid, "email": DATOS["email"], "estado": "PENDIENTE", "rol": "VECINO", "creado_at": instante}
    token = {"id": uuid4(), "proposito": "VERIFICAR_EMAIL", "consumido_at": instante if caso == "usado" else None,
             "expira_at": instante if caso == "vencido" else instante + timedelta(hours=1)}
    conn.execute.return_value.fetchone.side_effect = [None if caso == "ausente" else referencia, usuario, token]
    res = post("verificacion-email/confirmar", {"token": "vrf_" + "x" * 32})
    assert res.status_code == estado
    if codigo:
        assert res.json()["code"] == codigo
    else:
        assert res.json()["estado"] == "ACTIVA"
        assert sum("FOR UPDATE" in c.args[0] for c in conn.execute.call_args_list) == 2


@pytest.fixture
def entorno_correo(monkeypatch):
    for clave in list(os.environ):
        if clave.startswith("SALVABOLSA_SMTP_") or clave in {"SALVABOLSA_CORREO_CONSOLA", "SALVABOLSA_WEB_URL"}:
            monkeypatch.delenv(clave)


def test_correo_sin_configuracion(entorno_correo):
    with pytest.raises(RuntimeError, match="no está configurado"):
        correo.enviar(DATOS["email"], "Asunto", "texto")


def test_consola(entorno_correo, monkeypatch, capsys, caplog):
    monkeypatch.setenv("SALVABOLSA_CORREO_CONSOLA", "1")
    correo_cuenta.EnvioPendiente(DATOS["email"], "VERIFICAR_EMAIL", "vrf_prueba").enviar()
    assert "http://localhost:5173/verificar-correo?token=vrf_prueba" in capsys.readouterr().out
    assert "vrf_prueba" not in caplog.text and DATOS["email"] not in caplog.text


@pytest.mark.parametrize("tls", ["0", "1"])
def test_smtp(entorno_correo, monkeypatch, tls, caplog):
    for clave, valor in {"HOST": "smtp.example.com", "PORT": "2525", "USER": "usuario",
                        "PASSWORD": "secreto", "FROM": "salva@example.com", "TLS": tls}.items():
        monkeypatch.setenv("SALVABOLSA_SMTP_" + clave, valor)
    smtp = MagicMock()
    monkeypatch.setattr(correo.smtplib, "SMTP", smtp)
    correo.enviar(DATOS["email"], "Asunto", "vrf_prueba")
    smtp.assert_called_once_with("smtp.example.com", 2525, timeout=10)
    sesion = smtp.return_value.__enter__.return_value
    assert sesion.starttls.call_count == int(tls)
    sesion.login.assert_called_once_with("usuario", "secreto")
    mensaje = sesion.send_message.call_args.args[0]
    assert mensaje["To"] == DATOS["email"] and mensaje["From"] == "salva@example.com"
    assert "vrf_prueba" in mensaje.get_content()
    assert not caplog.text


@pytest.fixture
def cuenta_postgres(monkeypatch, firmar_sesion_real):
    if os.getenv("SALVA_TEST_POSTGRES") != "1":
        pytest.skip("Requiere PostgreSQL: SALVA_TEST_POSTGRES=1")
    datos = DATOS | {"email": f"{uuid4()}@example.com"}
    enviados = []
    def enviar(destinatario, asunto, texto):
        # Otra conexión solo puede ver la cuenta si el commit ya ocurrió.
        with psycopg.connect(row_factory=dict_row) as conn:
            assert conn.execute("SELECT id FROM salvabolsa.usuarios WHERE email=%s", (destinatario,)).fetchone()
        enviados.append(parse_qs(urlparse(texto.splitlines()[-1]).query)["token"][0])
    monkeypatch.setattr(correo, "enviar", enviar)
    try:
        yield datos, enviados
    finally:
        with psycopg.connect(row_factory=dict_row) as conn:
            fila = conn.execute("SELECT id FROM salvabolsa.usuarios WHERE email=%s", (datos["email"],)).fetchone()
            if fila:
                uid = fila["id"]
                for tabla in ("sesiones", "preferencias_canal", "consentimientos", "tokens_cuenta"):
                    conn.execute(f"DELETE FROM salvabolsa.{tabla} WHERE usuario_id=%s", (uid,))
                conn.execute("DELETE FROM salvabolsa.vecinos WHERE id=%s", (uid,))
                conn.execute("DELETE FROM salvabolsa.usuarios WHERE id=%s", (uid,))


def confirmar(token):
    return post("verificacion-email/confirmar", {"token": token})


def test_ciclo_real(cuenta_postgres):
    datos, enviados = cuenta_postgres
    res = post("registro/vecino", datos | {"email": datos["email"].upper()})
    assert res.status_code == 201
    assert res.json()["email"] == datos["email"]
    assert post("login", {"email": datos["email"], "password": datos["password"]}).status_code == 401
    assert confirmar(enviados[0]).status_code == 200
    assert confirmar(enviados[0]).status_code == 409
    login = post("login", {"email": datos["email"], "password": datos["password"]})
    assert login.status_code == 200
    perfil = TestClient(app).get("/api/v1/vecinos/me", headers={"Authorization": "Bearer " + login.json()["accessToken"]})
    assert perfil.status_code == 200
    assert perfil.json()["preferencias"] == {"anticipacionRecordatorioMin": 30, "canales": ["EMAIL", "PUSH"]}
    repetida = post("registro/vecino", datos | {"email": datos["email"].upper()})
    assert repetida.status_code == 409 and repetida.json()["details"][0]["valor"] == datos["email"]
    with psycopg.connect(row_factory=dict_row) as conn:
        usuario = conn.execute("SELECT * FROM salvabolsa.usuarios WHERE email=%s", (datos["email"],)).fetchone()
        assert usuario["password_hash"].startswith("$argon2id$")
        consentimientos = conn.execute("SELECT tipo,version_documento FROM salvabolsa.consentimientos WHERE usuario_id=%s", (usuario["id"],)).fetchall()
        assert {(c["tipo"], c["version_documento"]) for c in consentimientos} == {("TERMINOS", "1.0"), ("PRIVACIDAD", "1.0")}
        fila = conn.execute("SELECT * FROM salvabolsa.tokens_cuenta WHERE usuario_id=%s", (usuario["id"],)).fetchone()
        assert fila["token_hash"] == sha256(enviados[0].encode()).digest()
        assert fila["expira_at"] - fila["creado_at"] == timedelta(hours=24)


def test_reenvio_real(cuenta_postgres):
    datos, enviados = cuenta_postgres
    assert post("registro/vecino", datos).status_code == 201
    res = post("verificacion-email/reenviar", {"email": datos["email"].upper()})
    ausente = post("verificacion-email/reenviar", {"email": f"{uuid4()}@example.com"})
    assert res.status_code == ausente.status_code == 202 and res.json() == ausente.json()
    assert confirmar(enviados[0]).status_code == 409
    assert confirmar(enviados[1]).status_code == 200
    assert post("verificacion-email/reenviar", {"email": datos["email"]}).json() == res.json()
    assert len(enviados) == 2


def simultaneas(accion):
    barrera = Barrier(2)
    def llamada():
        barrera.wait(timeout=10)
        return accion()
    with ThreadPoolExecutor(max_workers=2) as executor:
        futuros = [executor.submit(llamada) for _ in range(2)]
        return [f.result(timeout=30) for f in futuros]


def test_registro_simultaneo(cuenta_postgres):
    datos, enviados = cuenta_postgres
    assert sorted(r.status_code for r in simultaneas(lambda: post("registro/vecino", datos))) == [201, 409]
    assert len(enviados) == 1


def test_confirmacion_simultanea(cuenta_postgres):
    datos, enviados = cuenta_postgres
    assert post("registro/vecino", datos).status_code == 201
    assert sorted(r.status_code for r in simultaneas(lambda: confirmar(enviados[0]))) == [200, 409]


def test_expiracion_exacta_real(cuenta_postgres, monkeypatch):
    datos, enviados = cuenta_postgres
    assert post("registro/vecino", datos).status_code == 201
    with psycopg.connect(row_factory=dict_row) as conn:
        fila = conn.execute("SELECT expira_at FROM salvabolsa.tokens_cuenta WHERE token_hash=%s",
                            (sha256(enviados[0].encode()).digest(),)).fetchone()
    monkeypatch.setattr(reloj, "ahora", lambda conn: fila["expira_at"])
    res = confirmar(enviados[0])
    assert res.status_code == 422 and res.json()["code"] == "ENLACE_EXPIRADO"


@pytest.mark.parametrize("proposito,prefijo", [("VERIFICAR_EMAIL", "vrf_"),
    ("CAMBIAR_EMAIL", "vrf_"), ("RESTABLECER_PASSWORD", "rst_")])
def test_emision_hash_y_consumo(simulada, proposito, prefijo):
    conn, instante = simulada
    conn.execute.return_value.fetchone.return_value = {"email": DATOS["email"]}
    uid = uuid4()
    envio = correo_cuenta.emitir_token(conn, uid, proposito, timedelta(hours=24), "nuevo@example.com")
    assert envio.token.startswith(prefijo) and len(envio.token) >= 47
    assert envio.destinatario == "nuevo@example.com"
    assert envio.token not in repr(envio) and envio.destinatario not in repr(envio)
    llamadas = conn.execute.call_args_list
    assert "FOR UPDATE" in llamadas[0].args[0]
    assert "consumido_at IS NULL" in llamadas[1].args[0]
    assert llamadas[1].args[1] == (instante, uid, proposito)
    assert llamadas[2].args[1] == (uid, proposito, sha256(envio.token.encode()).digest(),
                                  "nuevo@example.com", instante, instante + timedelta(hours=24))
    assert envio.token not in str(llamadas)


@pytest.mark.parametrize("constraint", ["uq_usuarios_email", "otra_restriccion"])
def test_unique_violation_solo_email(simulada, constraint):
    conn, _ = simulada
    class Duplicado(psycopg.errors.UniqueViolation):
        @property
        def diag(self):
            return type("Diagnostico", (), {"constraint_name": constraint})()
    conn.execute.return_value.fetchone.side_effect = [{"id": uuid4()}, Duplicado()]
    if constraint == "uq_usuarios_email":
        res = post("registro/vecino", DATOS)
        assert res.status_code == 409 and res.json()["code"] == "EMAIL_YA_REGISTRADO"
        assert res.json()["details"][0]["valor"] == DATOS["email"]
    else:
        with pytest.raises(Duplicado):
            post("registro/vecino", DATOS)
    assert conn.__exit__.call_args.args[0] is Duplicado


def test_fallo_auditoria_revierte_y_no_envia(simulada, monkeypatch):
    conn, instante = simulada
    usuario = {"id": uuid4(), "email": DATOS["email"], "rol": "VECINO", "estado": "PENDIENTE", "creado_at": instante}
    conn.execute.return_value.fetchone.side_effect = [{"id": uuid4()}, usuario, usuario]
    monkeypatch.setattr(registro.auditoria, "registrar", MagicMock(side_effect=RuntimeError("fallo")))
    enviar = MagicMock()
    monkeypatch.setattr(correo, "enviar", enviar)
    with pytest.raises(RuntimeError):
        post("registro/vecino", DATOS)
    assert conn.__exit__.call_args.args[0] is RuntimeError
    enviar.assert_not_called()


def test_confirmacion_no_restringe_sesion_valida(simulada, firmar):
    conn, _ = simulada
    conn.execute.return_value.fetchone.return_value = None
    res = post("verificacion-email/confirmar", {"token": "vrf_" + "x" * 32},
               headers=firmar(uuid4(), rol="VECINO"))
    assert res.status_code == 404


def test_reenvio_no_restringe_sesion_valida(simulada, firmar):
    conn, _ = simulada
    conn.execute.return_value.fetchone.return_value = None
    assert post("verificacion-email/reenviar", {"email": DATOS["email"]},
                headers=firmar(uuid4(), rol="VECINO")).status_code == 202


def test_smtp_fallido_conserva_cuenta_real(cuenta_postgres, monkeypatch, caplog):
    datos, _ = cuenta_postgres
    monkeypatch.setattr(correo, "enviar", MagicMock(side_effect=RuntimeError("vrf_secreto " + datos["email"])))
    assert post("registro/vecino", datos).status_code == 201
    assert post("verificacion-email/reenviar", {"email": datos["email"]}).status_code == 202
    with psycopg.connect(row_factory=dict_row) as conn:
        usuario = conn.execute("SELECT id,estado FROM salvabolsa.usuarios WHERE email=%s", (datos["email"],)).fetchone()
        assert usuario["estado"] == "PENDIENTE"
        tokens = conn.execute("SELECT consumido_at FROM salvabolsa.tokens_cuenta WHERE usuario_id=%s", (usuario["id"],)).fetchall()
        assert len(tokens) == 2 and sum(t["consumido_at"] is None for t in tokens) == 1
    assert "vrf_secreto" not in caplog.text and datos["email"] not in caplog.text


def test_otro_proposito_real(cuenta_postgres):
    datos, enviados = cuenta_postgres
    assert post("registro/vecino", datos).status_code == 201
    with psycopg.connect(row_factory=dict_row) as conn:
        uid = conn.execute("SELECT id FROM salvabolsa.usuarios WHERE email=%s", (datos["email"],)).fetchone()["id"]
        envio = correo_cuenta.emitir_token(conn, uid, "RESTABLECER_PASSWORD", timedelta(hours=1))
    assert confirmar(envio.token).status_code == 404
    assert confirmar("vrf_" + "x" * 43).status_code == 404
    assert confirmar(enviados[0]).status_code == 200
