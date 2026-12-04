from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import os
from threading import Barrier
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import jwt
import psycopg
from psycopg.rows import dict_row
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.servicios import reloj, sesiones
from app.servicios.claves import hash_clave
from app.nucleo.errores import ErrorAPI


BASE = "/api/v1/auth"
PERFIL = "/api/v1/vecinos/me"
PLANTILLAS = "/api/v1/comercios/me/plantillas"
PASSWORD = "Una contraseña de prueba"


def cabecera(tokens):
    return {"Authorization": "Bearer " + tokens["accessToken"]}


def claims_de(tokens):
    return jwt.decode(tokens["accessToken"], os.environ["SALVABOLSA_JWT_PUBLIC_KEY"], algorithms=["RS256"])


def firmar_claims(claims):
    return {"Authorization": "Bearer " + jwt.encode(
        claims, os.environ["SALVABOLSA_JWT_PRIVATE_KEY"], algorithm="RS256")}


@pytest.fixture
def sin_base(monkeypatch):
    def prohibida(*args, **kwargs):
        pytest.fail("Esta prueba no debe abrir una conexión")
    monkeypatch.setattr(psycopg, "connect", prohibida)


@pytest.mark.parametrize("ruta,datos", [
    ("login", {}), ("login", {"email": "invalido", "password": "secreto"}),
    ("login", {"email": "ana@example.com", "password": 12}),
    ("refresh", {}), ("refresh", {"refreshToken": ""}), ("refresh", {"refreshToken": 12}),
])
def test_schema_400_sin_filtrar_secretos(ruta, datos, sin_base):
    respuesta = TestClient(app).post(f"{BASE}/{ruta}", json=datos)
    assert respuesta.status_code == 400
    assert respuesta.json()["code"] == "VALIDACION_ESQUEMA"
    assert "secreto" not in respuesta.text
    for detalle in respuesta.json()["details"]:
        if detalle["campo"] in {"password", "refreshToken"}:
            assert "valor" not in detalle


@pytest.mark.parametrize("ruta,datos", [
    ("login", {"email": "ana@example.com", "password": "prueba"}),
    ("refresh", {"refreshToken": "rft_falso"}),
])
@pytest.mark.parametrize("autorizacion", ["Bearer falso", "Basic falso", "Bearer", ""])
def test_authorization_opcional_pero_invalida_401(ruta, datos, autorizacion, firmar_sesion_real, sin_base):
    res = TestClient(app).post(f"{BASE}/{ruta}", json=datos, headers={"Authorization": autorizacion})
    assert res.status_code == 401
    assert res.json()["code"] == "CREDENCIALES_INVALIDAS"


def test_logout_sin_sesion(sin_base):
    assert TestClient(app).post(BASE + "/logout").status_code == 401


@pytest.mark.parametrize("cambio", [{"sid": None}, {"sid": "invalido"}, {"exp": 1}])
def test_claims_invalidos_no_consultan_base(cambio, firmar_sesion_real, sin_base):
    claims = {"sub": str(uuid4()), "sid": str(uuid4()), "rol": "VECINO", "exp": 4102444800} | cambio
    if cambio.get("sid", "") is None:
        claims.pop("sid")
    res = TestClient(app).get(PERFIL, headers=firmar_claims(claims))
    assert res.status_code == 401
    assert res.json()["code"] == ("TOKEN_EXPIRADO" if "exp" in cambio else "CREDENCIALES_INVALIDAS")


@pytest.mark.parametrize("rol,cid", [("COMERCIANTE", uuid4()), ("VECINO", str(uuid4()))])
def test_rol_y_comercio_contrastados_con_base(rol, cid, monkeypatch, firmar_sesion_real, sin_base):
    monkeypatch.setattr(sesiones, "tocar_sesion", lambda sid, sub: {"rol": "VECINO", "cid": None})
    claims = {"sub": str(uuid4()), "sid": str(uuid4()), "rol": rol, "cid": str(cid), "exp": 4102444800}
    assert TestClient(app).get(PERFIL, headers=firmar_claims(claims)).status_code == 401


def test_clave_privada_ausente(monkeypatch):
    monkeypatch.delenv("SALVABOLSA_JWT_PRIVATE_KEY", raising=False)
    with pytest.raises(ErrorAPI) as error:
        sesiones._tokens(None, {"id": uuid4(), "rol": "VECINO"}, uuid4(), datetime.now(reloj.SANTIAGO))
    assert (error.value.estado, error.value.codigo) == (500, "ERROR_INTERNO")


def test_retry_after_redondea_arriba():
    instante = datetime.now(reloj.SANTIAGO)
    error = sesiones._bloqueada(instante + timedelta(seconds=1, microseconds=1), instante)
    assert error.encabezados == {"Retry-After": "2"}
    assert error.detalles[0]["campo"] == "desbloqueoEn"


@pytest.fixture
def conexion_simulada(monkeypatch):
    conn = MagicMock()
    conn.__enter__.return_value = conn
    conn.__exit__.return_value = False
    monkeypatch.setattr(psycopg, "connect", lambda **kwargs: conn)
    instante = datetime.now(reloj.SANTIAGO)
    monkeypatch.setattr(reloj, "ahora", lambda conexion: instante)
    return conn, instante


@pytest.fixture
def usuario_simulado():
    return {"id": uuid4(), "rol": "VECINO", "estado": "ACTIVA", "fallos_login": 0,
            "bloqueado_hasta": None, "password_hash": hash_clave(PASSWORD)}


@pytest.mark.parametrize("estado", [None, "ACTIVA", "PENDIENTE", "ELIMINADA"])
def test_login_generico_confirma_transaccion_antes_del_error(conexion_simulada, usuario_simulado, estado):
    conn, _ = conexion_simulada
    usuario = usuario_simulado | {"estado": estado} if estado else None
    conn.execute.return_value.fetchone.return_value = usuario
    res = TestClient(app).post(BASE + "/login", json={"email": "ana@example.com", "password": "mala"})
    assert res.status_code == 401
    assert res.json()["message"] == "Correo o contraseña incorrectos"
    conn.__exit__.assert_called_once_with(None, None, None)
    actualizaciones = [c for c in conn.execute.call_args_list if c.args[0].lstrip().startswith("UPDATE")]
    assert len(actualizaciones) == (1 if estado == "ACTIVA" else 0)
    if actualizaciones:
        assert actualizaciones[0].args[1] == (1, usuario["id"])


def test_quinto_fallo_se_guarda_con_auditoria_sin_secretos(conexion_simulada, usuario_simulado):
    conn, instante = conexion_simulada
    conn.execute.return_value.fetchone.return_value = usuario_simulado | {"fallos_login": 4}
    res = TestClient(app).post(BASE + "/login", json={"email": "ana@example.com", "password": "mala"})
    assert res.status_code == 423
    assert res.headers["Retry-After"] == "900"
    conn.__exit__.assert_called_once_with(None, None, None)
    auditorias = [c for c in conn.execute.call_args_list if "INSERT INTO salvabolsa.auditoria" in c.args[0]]
    assert len(auditorias) == 1
    valores = auditorias[0].args[1]
    assert valores[:2] == ("SISTEMA", "CUENTA_BLOQUEADA")
    assert valores[4] is None
    assert valores[5].obj == {"estado": "ACTIVA"}
    assert valores[6].obj == {"estado": "BLOQUEADA"}
    assert "mala" not in res.text


def test_bloqueo_no_verifica_ni_cuenta_clave(conexion_simulada, usuario_simulado, monkeypatch):
    conn, instante = conexion_simulada
    conn.execute.return_value.fetchone.return_value = usuario_simulado | {
        "estado": "BLOQUEADA", "fallos_login": 5, "bloqueado_hasta": instante + timedelta(minutes=15)}
    verificar = MagicMock(side_effect=AssertionError("No debe evaluar la contraseña mientras está bloqueada"))
    monkeypatch.setattr(sesiones, "verificar_clave", verificar)
    res = TestClient(app).post(BASE + "/login", json={"email": "ana@example.com", "password": PASSWORD})
    assert res.status_code == 423
    verificar.assert_not_called()
    assert not any(c.args[0].lstrip().startswith("UPDATE") for c in conn.execute.call_args_list)


def test_desbloqueo_se_confirma_incluso_con_clave_mala(conexion_simulada, usuario_simulado):
    conn, instante = conexion_simulada
    conn.execute.return_value.fetchone.return_value = usuario_simulado | {
        "estado": "BLOQUEADA", "fallos_login": 5, "bloqueado_hasta": instante}
    res = TestClient(app).post(BASE + "/login", json={"email": "ana@example.com", "password": "mala"})
    assert res.status_code == 401
    conn.__exit__.assert_called_once_with(None, None, None)
    actualizaciones = [c for c in conn.execute.call_args_list if c.args[0].lstrip().startswith("UPDATE")]
    assert "estado='ACTIVA'" in actualizaciones[0].args[0]
    assert actualizaciones[1].args[1] == (1, usuario_simulado["id"])


def test_login_emite_token_real_y_solo_persiste_hash(conexion_simulada, usuario_simulado, firmar_sesion_real):
    conn, instante = conexion_simulada
    conn.execute.return_value.fetchone.return_value = usuario_simulado
    res = TestClient(app).post(BASE + "/login", json={"email": "ANA@example.com", "password": PASSWORD})
    assert res.status_code == 200
    tokens = res.json()
    claims = claims_de(tokens)
    assert claims["rol"] == "VECINO"
    assert claims["sub"] == str(usuario_simulado["id"])
    assert claims["exp"] - claims["iat"] == 1800
    assert "comercioId" not in tokens
    assert conn.execute.call_args_list[0].args[1] == ("ana@example.com",)
    insert = next(c for c in conn.execute.call_args_list if "INSERT INTO salvabolsa.sesiones" in c.args[0])
    assert insert.args[1][2] == sesiones._huella(tokens["refreshToken"])
    assert tokens["refreshToken"] not in str(conn.execute.call_args_list)
    conn.__exit__.assert_called_once_with(None, None, None)


@pytest.mark.parametrize("caso,codigo", [("ausente", "CREDENCIALES_INVALIDAS"),
                                        ("revocada", "CREDENCIALES_INVALIDAS"),
                                        ("expirada", "TOKEN_EXPIRADO")])
def test_tocar_sesion_rechaza_sin_actualizar(conexion_simulada, usuario_simulado, caso, codigo):
    conn, instante = conexion_simulada
    sesion = {"revocada_at": instante if caso == "revocada" else None,
              "expira_at": instante if caso == "expirada" else instante + timedelta(minutes=1)}
    conn.execute.return_value.fetchone.side_effect = [usuario_simulado, None if caso == "ausente" else sesion]
    with pytest.raises(ErrorAPI) as error:
        sesiones.tocar_sesion(uuid4(), usuario_simulado["id"])
    assert error.value.codigo == codigo
    assert not any(c.args[0].lstrip().startswith("UPDATE") for c in conn.execute.call_args_list)


def test_auditoria_fallida_revierte_bloqueo(conexion_simulada, usuario_simulado, monkeypatch):
    conn, _ = conexion_simulada
    conn.execute.return_value.fetchone.return_value = usuario_simulado | {"fallos_login": 4}
    def fallar(*args, **kwargs):
        raise RuntimeError("Fallo de persistencia")
    monkeypatch.setattr(sesiones.auditoria, "registrar", fallar)
    with pytest.raises(RuntimeError):
        sesiones.iniciar_sesion("ana@example.com", "mala")
    assert conn.__exit__.call_args.args[0] is RuntimeError


@pytest.fixture
def cuentas(firmar_sesion_real):
    if os.getenv("SALVA_TEST_POSTGRES") != "1":
        pytest.skip("Requiere PostgreSQL: SALVA_TEST_POSTGRES=1")
    filas = []
    clave_hash = hash_clave(PASSWORD)
    with psycopg.connect(row_factory=dict_row) as conn:
        for rol in ("VECINO", "COMERCIO"):
            uid = uuid4()
            email = f"{uid}@example.com"
            conn.execute("""INSERT INTO salvabolsa.usuarios
                (id,email,nombre,telefono,password_hash,rol,estado)
                VALUES (%s,%s,'Prueba','+56912345678',%s,%s,'ACTIVA')""", (uid, email, clave_hash, rol))
            cid = None
            if rol == "VECINO":
                conn.execute("""INSERT INTO salvabolsa.vecinos(id,comuna,recordatorio_id)
                    SELECT %s,'Temuco',id FROM salvabolsa.opciones_recordatorio WHERE minutos=30""", (uid,))
                conn.execute("INSERT INTO salvabolsa.preferencias_canal VALUES (%s,'EMAIL',true)", (uid,))
            else:
                cid = conn.execute("""INSERT INTO salvabolsa.comercios
                    (usuario_id,rut,credencial_comercial,nombre,direccion,comuna,telefono,
                     latitud,longitud,cierre_habitual,retiro_inicio_habitual,retiro_fin_habitual)
                    VALUES (%s,%s,'prueba','Prueba','Centro','Temuco','+56912345678',
                            -38,-72,'20:00','16:00','19:00') RETURNING id""",
                                   (uid, uuid4().hex[:12])).fetchone()["id"]
            filas.append({"id": uid, "email": email, "cid": cid})
    try:
        yield filas
    finally:
        ids = [fila["id"] for fila in filas]
        with psycopg.connect() as conn:
            conn.execute("DELETE FROM salvabolsa.sesiones WHERE usuario_id=ANY(%s)", (ids,))
            conn.execute("DELETE FROM salvabolsa.preferencias_canal WHERE usuario_id=ANY(%s)", (ids,))
            conn.execute("DELETE FROM salvabolsa.vecinos WHERE id=ANY(%s)", (ids,))
            conn.execute("DELETE FROM salvabolsa.comercios WHERE usuario_id=ANY(%s)", (ids,))
            conn.execute("DELETE FROM salvabolsa.usuarios WHERE id=ANY(%s)", (ids,))


def login(cuenta, password=PASSWORD):
    return TestClient(app).post(BASE + "/login", json={"email": cuenta["email"].upper(), "password": password})


def leer_usuario(cuenta):
    with psycopg.connect(row_factory=dict_row) as conn:
        return conn.execute("SELECT * FROM salvabolsa.usuarios WHERE id=%s", (cuenta["id"],)).fetchone()


def leer_sesion(sid):
    with psycopg.connect(row_factory=dict_row) as conn:
        return conn.execute("SELECT * FROM salvabolsa.sesiones WHERE id=%s", (sid,)).fetchone()


@pytest.mark.parametrize("indice,rol,segundos", [(0, "VECINO", 1800), (1, "COMERCIANTE", 43200)])
def test_login_real_entra_rutas_y_respuestas(cuentas, indice, rol, segundos):
    cuenta = cuentas[indice]
    respuesta = login(cuenta)
    assert respuesta.status_code == 200, respuesta.text
    tokens = respuesta.json()
    campos = {"accessToken", "tokenType", "expiresIn", "refreshToken", "rol", "usuarioId"}
    assert set(tokens) == campos | ({"comercioId"} if indice else set())
    assert (tokens["tokenType"], tokens["rol"], tokens["expiresIn"]) == ("Bearer", rol, segundos)
    claims = claims_de(tokens)
    assert claims["exp"] - claims["iat"] == segundos
    assert claims["sub"] == str(cuenta["id"])
    sid = UUID(claims["sid"])
    sesion = leer_sesion(sid)
    assert sesion["refresh_hash"] == sesiones._huella(tokens["refreshToken"])
    assert (sesion["expira_at"] - sesion["ultima_actividad_at"]).total_seconds() == segundos
    cliente = TestClient(app)
    propia, otra = (PLANTILLAS, PERFIL) if indice else (PERFIL, PLANTILLAS)
    assert cliente.get(propia, headers=cabecera(tokens)).status_code == 200
    assert cliente.get(otra, headers=cabecera(tokens)).status_code == 403
    if indice:
        assert tokens["comercioId"] == str(cuenta["cid"])
        assert cliente.get(PLANTILLAS + "/" + str(uuid4()), headers=cabecera(tokens)).status_code == 404
    else:
        assert "cid" not in claims


def test_credenciales_genericas_y_fallos_solo_activa(cuentas):
    cuenta = cuentas[0]
    respuestas = [login({"email": f"{uuid4()}@example.com"}, "mala"), login(cuenta, "mala")]
    for estado in ("PENDIENTE", "ELIMINADA"):
        with psycopg.connect() as conn:
            conn.execute("UPDATE salvabolsa.usuarios SET estado=%s WHERE id=%s", (estado, cuenta["id"]))
        respuestas.append(login(cuenta))
        assert leer_usuario(cuenta)["fallos_login"] == 1
    for res in respuestas:
        assert res.status_code == 401
        assert res.json()["code"] == "CREDENCIALES_INVALIDAS"
        assert res.json()["message"] == "Correo o contraseña incorrectos"
        assert res.json()["details"] == []


def test_quinto_fallo_bloquea_y_desbloqueo_exacto(cuentas, monkeypatch):
    cuenta = cuentas[0]
    instante = datetime.now(reloj.SANTIAGO)
    monkeypatch.setattr(reloj, "ahora", lambda conn: instante)
    for _ in range(4):
        assert login(cuenta, "mala").status_code == 401
    quinto = login(cuenta, "mala")
    assert quinto.status_code == 423
    assert quinto.headers["Retry-After"] == "900"
    assert quinto.json()["details"][0]["valor"] == (instante + timedelta(minutes=15)).isoformat()
    assert login(cuenta).status_code == 423
    assert leer_usuario(cuenta)["fallos_login"] == 5
    instante += timedelta(minutes=15)
    assert login(cuenta).status_code == 200
    usuario = leer_usuario(cuenta)
    assert (usuario["estado"], usuario["fallos_login"], usuario["bloqueado_hasta"]) == ("ACTIVA", 0, None)
    with psycopg.connect(row_factory=dict_row) as conn:
        eventos = conn.execute("""SELECT accion,actor_tipo,actor_usuario_id,antes,despues
            FROM salvabolsa.auditoria WHERE entidad='usuarios' AND entidad_id=%s ORDER BY creado_at""",
                               (str(cuenta["id"]),)).fetchall()
    assert {e["accion"] for e in eventos} == {"CUENTA_BLOQUEADA", "CUENTA_DESBLOQUEADA"}
    assert all(e["actor_tipo"] == "SISTEMA" and e["actor_usuario_id"] is None for e in eventos)


def test_exito_reinicia_fallos(cuentas):
    assert login(cuentas[0], "mala").status_code == 401
    assert login(cuentas[0]).status_code == 200
    assert leer_usuario(cuentas[0])["fallos_login"] == 0


def simultaneas(accion):
    barrera = Barrier(2)
    def llamada():
        barrera.wait(timeout=10)
        return accion()
    with ThreadPoolExecutor(max_workers=2) as ejecutor:
        futuros = [ejecutor.submit(llamada) for _ in range(2)]
        return [f.result(timeout=30) for f in futuros]


def test_dos_fallos_simultaneos_no_pierden_conteo(cuentas):
    respuestas = simultaneas(lambda: login(cuentas[0], "mala"))
    assert [r.status_code for r in respuestas] == [401, 401]
    assert leer_usuario(cuentas[0])["fallos_login"] == 2


def refresh(token):
    return TestClient(app).post(BASE + "/refresh", json={"refreshToken": token})


def test_refresh_rota_y_rechaza_anterior_y_falso(cuentas):
    primero = login(cuentas[0]).json()
    renovacion = refresh(primero["refreshToken"])
    assert renovacion.status_code == 200
    segundo = renovacion.json()
    assert segundo["refreshToken"] != primero["refreshToken"]
    assert claims_de(primero)["sid"] == claims_de(segundo)["sid"]
    assert refresh(primero["refreshToken"]).status_code == 401
    assert refresh("rft_falso").status_code == 401
    assert refresh(segundo["refreshToken"]).status_code == 200


def test_refresh_simultaneo_un_solo_ganador(cuentas):
    tokens = login(cuentas[0]).json()
    respuestas = simultaneas(lambda: refresh(tokens["refreshToken"]))
    assert sorted(r.status_code for r in respuestas) == [200, 401]


def test_logout_revoca_access_y_refresh(cuentas):
    tokens = login(cuentas[0]).json()
    cliente = TestClient(app)
    assert cliente.post(BASE + "/logout", headers=cabecera(tokens)).status_code == 204
    for ruta in (BASE + "/logout",):
        assert cliente.post(ruta, headers=cabecera(tokens)).status_code == 401
    assert cliente.get(PERFIL, headers=cabecera(tokens)).status_code == 401
    assert refresh(tokens["refreshToken"]).status_code == 401


@pytest.mark.parametrize("indice,segundos", [(0, 1800), (1, 43200)])
def test_actividad_desplaza_expiracion_sin_cambiar_access(cuentas, monkeypatch, indice, segundos):
    instante = datetime.now(reloj.SANTIAGO)
    monkeypatch.setattr(reloj, "ahora", lambda conn: instante)
    tokens = login(cuentas[indice]).json()
    sid = claims_de(tokens)["sid"]
    instante += timedelta(seconds=60)
    ruta = PLANTILLAS if indice else PERFIL
    assert TestClient(app).get(ruta, headers=cabecera(tokens)).status_code == 200
    fila = leer_sesion(sid)
    assert fila["ultima_actividad_at"] == instante
    assert fila["expira_at"] == instante + timedelta(seconds=segundos)
    assert claims_de(tokens)["exp"] == int((instante - timedelta(seconds=60)).timestamp()) + segundos
    instante = fila["expira_at"]
    for respuesta in (TestClient(app).get(ruta, headers=cabecera(tokens)), refresh(tokens["refreshToken"])):
        assert respuesta.status_code == 401
        assert respuesta.json()["code"] == "TOKEN_EXPIRADO"


@pytest.mark.parametrize("tipo", ["ausente", "ajeno", "inexistente", "rol", "cid"])
def test_sid_y_identidad_reales(cuentas, tipo):
    tokens = login(cuentas[1]).json()
    claims = claims_de(tokens)
    if tipo == "ausente":
        claims.pop("sid")
    elif tipo == "ajeno":
        claims["sub"] = str(cuentas[0]["id"])
    elif tipo == "inexistente":
        claims["sid"] = str(uuid4())
    elif tipo == "rol":
        claims["rol"] = "VECINO"
        claims.pop("cid")
    else:
        claims["cid"] = str(uuid4())
    res = TestClient(app).get(PLANTILLAS, headers=firmar_claims(claims))
    assert res.status_code == 401
    assert res.json()["code"] == "CREDENCIALES_INVALIDAS"


@pytest.mark.parametrize("estado", ["BLOQUEADA", "PENDIENTE", "ELIMINADA"])
def test_refresh_exige_cuenta_activa(cuentas, estado):
    tokens = login(cuentas[0]).json()
    with psycopg.connect() as conn:
        conn.execute("UPDATE salvabolsa.usuarios SET estado=%s WHERE id=%s", (estado, cuentas[0]["id"]))
    assert refresh(tokens["refreshToken"]).status_code == 401
    esperado = 200 if estado == "BLOQUEADA" else 401
    assert TestClient(app).get(PERFIL, headers=cabecera(tokens)).status_code == esperado
