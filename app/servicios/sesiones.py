from datetime import timedelta
from hashlib import sha256
from math import ceil
from os import getenv
import secrets
from uuid import uuid4

import jwt
import psycopg
from psycopg.rows import dict_row

from app.nucleo.errores import ErrorAPI
from . import auditoria, reloj
from .claves import HASH_FICTICIO, verificar_clave


def _invalida():
    return ErrorAPI(401, "CREDENCIALES_INVALIDAS", "La credencial no es válida.")


def _duracion(usuario):
    return 43200 if usuario["rol"] == "COMERCIO" else 1800


def _identidad(conn, usuario):
    identidad = {"rol": "VECINO", "cid": None}
    if usuario["rol"] == "COMERCIO":
        comercio = conn.execute("SELECT id FROM salvabolsa.comercios WHERE usuario_id=%s",
                                (usuario["id"],)).fetchone()
        if comercio is None:
            raise _invalida()
        identidad = {"rol": "COMERCIANTE", "cid": comercio["id"]}
    return identidad


def _tokens(conn, usuario, sid, instante):
    clave = getenv("SALVABOLSA_JWT_PRIVATE_KEY")
    if not clave:
        raise ErrorAPI(500, "ERROR_INTERNO", "La emisión de sesión no está configurada.")
    identidad = _identidad(conn, usuario)
    segundos = _duracion(usuario)
    claims = {"sub": str(usuario["id"]), "rol": identidad["rol"], "sid": str(sid),
              "iat": int(instante.timestamp()), "exp": int(instante.timestamp()) + segundos}
    if identidad["cid"] is not None:
        claims["cid"] = str(identidad["cid"])
    try:
        access = jwt.encode(claims, clave, algorithm="RS256")
    except (ValueError, TypeError, jwt.InvalidKeyError):
        raise ErrorAPI(500, "ERROR_INTERNO", "La emisión de sesión no está configurada.") from None
    respuesta = {"accessToken": access, "tokenType": "Bearer", "expiresIn": segundos,
                 "refreshToken": "rft_" + secrets.token_urlsafe(32),
                 "rol": identidad["rol"], "usuarioId": str(usuario["id"])}
    if identidad["cid"] is not None:
        respuesta["comercioId"] = str(identidad["cid"])
    return respuesta


def _huella(token):
    return sha256(token.encode("utf-8")).digest()


def _auditar(conn, accion, entidad, entidad_id, antes, despues):
    auditoria.registrar(conn, actor_tipo="SISTEMA", accion=accion, entidad=entidad,
                        entidad_id=entidad_id, antes=antes, despues=despues)


def _bloqueada(hasta, instante):
    detalles = []
    encabezados = {}
    if hasta is not None:
        detalles = [{"campo": "desbloqueoEn", "motivo": "Bloqueo temporal",
                     "valor": hasta.astimezone(reloj.SANTIAGO).isoformat()}]
        encabezados["Retry-After"] = str(max(0, ceil((hasta - instante).total_seconds())))
    return ErrorAPI(423, "CUENTA_BLOQUEADA",
                    "Tu cuenta está bloqueada por 15 minutos tras 5 intentos fallidos",
                    detalles, encabezados=encabezados)


def iniciar_sesion(email, password):
    error = None
    respuesta = None
    with psycopg.connect(row_factory=dict_row) as conn:
        usuario = conn.execute("SELECT * FROM salvabolsa.usuarios WHERE email=%s FOR UPDATE",
                               (email.lower(),)).fetchone()
        instante = reloj.ahora(conn)
        if usuario and usuario["estado"] == "BLOQUEADA":
            hasta = usuario["bloqueado_hasta"]
            if hasta is None or instante < hasta:
                error = _bloqueada(hasta, instante)
            else:
                conn.execute("""UPDATE salvabolsa.usuarios
                    SET estado='ACTIVA', fallos_login=0, bloqueado_hasta=NULL WHERE id=%s""",
                             (usuario["id"],))
                _auditar(conn, "CUENTA_DESBLOQUEADA", "usuarios", usuario["id"],
                         {"estado": "BLOQUEADA"}, {"estado": "ACTIVA"})
                usuario = usuario | {"estado": "ACTIVA", "fallos_login": 0}
        if error is None:
            valida = verificar_clave(password, usuario["password_hash"] if usuario else HASH_FICTICIO)
            if not usuario or usuario["estado"] != "ACTIVA" or not valida:
                error = ErrorAPI(401, "CREDENCIALES_INVALIDAS", "Correo o contraseña incorrectos")
                if usuario and usuario["estado"] == "ACTIVA":
                    fallos = usuario["fallos_login"] + 1
                    if fallos >= 5:
                        hasta = instante + timedelta(minutes=15)
                        conn.execute("""UPDATE salvabolsa.usuarios SET fallos_login=5,
                            estado='BLOQUEADA', bloqueado_hasta=%s WHERE id=%s""", (hasta, usuario["id"]))
                        _auditar(conn, "CUENTA_BLOQUEADA", "usuarios", usuario["id"],
                                 {"estado": "ACTIVA"}, {"estado": "BLOQUEADA"})
                        error = _bloqueada(hasta, instante)
                    else:
                        conn.execute("UPDATE salvabolsa.usuarios SET fallos_login=%s WHERE id=%s",
                                     (fallos, usuario["id"]))
            else:
                sid = uuid4()
                respuesta = _tokens(conn, usuario, sid, instante)
                conn.execute("UPDATE salvabolsa.usuarios SET fallos_login=0, bloqueado_hasta=NULL WHERE id=%s",
                             (usuario["id"],))
                conn.execute("""INSERT INTO salvabolsa.sesiones
                    (id, usuario_id, refresh_hash, creada_at, ultima_actividad_at, expira_at)
                    VALUES (%s,%s,%s,%s,%s,%s)""",
                             (sid, usuario["id"], _huella(respuesta["refreshToken"]), instante,
                              instante, instante + timedelta(seconds=_duracion(usuario))))
                _auditar(conn, "SESION_INICIADA", "sesiones", sid, None, {"revocada": False})
    # Los intentos fallidos y el desbloqueo deben quedar confirmados antes del error HTTP.
    if error is not None:
        raise error
    return respuesta


def _usuario(conn, sub):
    usuario = conn.execute("SELECT * FROM salvabolsa.usuarios WHERE id=%s FOR UPDATE", (sub,)).fetchone()
    if usuario is None or usuario["estado"] not in {"ACTIVA", "BLOQUEADA"}:
        raise _invalida()
    return usuario


def _validar(sesion, instante):
    if sesion is None or sesion["revocada_at"] is not None:
        raise _invalida()
    if instante >= sesion["expira_at"]:
        raise ErrorAPI(401, "TOKEN_EXPIRADO", "La sesión ha expirado.")


def _tocar(conn, sid, usuario, instante):
    conn.execute("""UPDATE salvabolsa.sesiones SET ultima_actividad_at=%s, expira_at=%s WHERE id=%s""",
                 (instante, instante + timedelta(seconds=_duracion(usuario)), sid))


def tocar_sesion(sid, sub):
    with psycopg.connect(row_factory=dict_row) as conn:
        usuario = _usuario(conn, sub)
        sesion = conn.execute("""SELECT * FROM salvabolsa.sesiones
            WHERE id=%s AND usuario_id=%s FOR UPDATE""", (sid, sub)).fetchone()
        instante = reloj.ahora(conn)
        _validar(sesion, instante)
        identidad = _identidad(conn, usuario)
        _tocar(conn, sid, usuario, instante)
        return identidad


def renovar_sesion(refresh_token):
    huella = _huella(refresh_token)
    with psycopg.connect(row_factory=dict_row) as conn:
        referencia = conn.execute("SELECT usuario_id FROM salvabolsa.sesiones WHERE refresh_hash=%s",
                                  (huella,)).fetchone()
        if referencia is None:
            raise _invalida()
        usuario = _usuario(conn, referencia["usuario_id"])
        if usuario["estado"] != "ACTIVA":
            raise _invalida()
        sesion = conn.execute("SELECT * FROM salvabolsa.sesiones WHERE refresh_hash=%s FOR UPDATE",
                              (huella,)).fetchone()
        instante = reloj.ahora(conn)
        _validar(sesion, instante)
        respuesta = _tokens(conn, usuario, sesion["id"], instante)
        conn.execute("UPDATE salvabolsa.sesiones SET refresh_hash=%s WHERE id=%s",
                     (_huella(respuesta["refreshToken"]), sesion["id"]))
        _tocar(conn, sesion["id"], usuario, instante)
        return respuesta


def cerrar_sesion(sid, sub):
    with psycopg.connect(row_factory=dict_row) as conn:
        _usuario(conn, sub)
        sesion = conn.execute("""SELECT * FROM salvabolsa.sesiones
            WHERE id=%s AND usuario_id=%s FOR UPDATE""", (sid, sub)).fetchone()
        instante = reloj.ahora(conn)
        _validar(sesion, instante)
        conn.execute("UPDATE salvabolsa.sesiones SET revocada_at=%s WHERE id=%s", (instante, sid))
        _auditar(conn, "SESION_CERRADA", "sesiones", sid, {"revocada": False}, {"revocada": True})


def revocar_todas(conn, usuario_id, instante):
    """El llamador mantiene bloqueado al usuario y audita en esta transacción."""
    conn.execute("""UPDATE salvabolsa.sesiones SET revocada_at=%s
        WHERE usuario_id=%s AND revocada_at IS NULL""", (instante, usuario_id))
