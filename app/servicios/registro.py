from datetime import timedelta
from hashlib import sha256
import logging
import re

import psycopg
from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row

from app.sesion import ErrorAPI
from . import auditoria, correo_cuenta, reloj
from .claves import hash_clave

VERSION_DOCUMENTO = "1.0"
VIGENCIA_VERIFICACION = timedelta(hours=24)
COMUNAS = {"TEMUCO": "Temuco", "PADRE_LAS_CASAS": "Padre Las Casas"}
MENSAJE_REENVIO = "Si el correo está registrado, recibirás un enlace en los próximos minutos"
logger = logging.getLogger(__name__)


def _regla(codigo, mensaje, campo, valor):
    return ErrorAPI(422, codigo, mensaje,
                    [{"campo": campo, "motivo": mensaje, "valor": valor}])


def _respuesta(usuario):
    return {"usuarioId": usuario["id"], "email": usuario["email"],
            "rol": "VECINO" if usuario["rol"] == "VECINO" else "COMERCIANTE",
            "estado": {"PENDIENTE": "PENDIENTE_VERIFICACION", "ACTIVA": "ACTIVA",
                       "BLOQUEADA": "BLOQUEADA_TEMPORAL"}[usuario["estado"]],
            "creadoEn": usuario["creado_at"].astimezone(reloj.SANTIAGO)}


def _enviar(envio):
    if envio is not None:
        try:
            envio.enviar()
        except Exception:
            logger.warning("No se pudo enviar el correo de cuenta.")


def registrar_vecino(datos):
    if not datos.aceptaTerminos:
        raise _regla("TERMINOS_NO_ACEPTADOS", "Debes aceptar los términos y la política de privacidad.",
                     "aceptaTerminos", "false")
    if datos.comuna not in COMUNAS:
        raise _regla("FUERA_DE_ZONA_PILOTO", "Salva Bolsa opera solo en Temuco y Padre Las Casas",
                     "comuna", datos.comuna)
    if not (8 <= len(datos.password) <= 72 and re.search(r"[A-Za-z]", datos.password)
            and re.search(r"[0-9]", datos.password)):
        raise _regla("PASSWORD_NO_CUMPLE", "La contraseña debe tener entre 8 y 72 caracteres con letras y números",
                     "password", "********")
    email = datos.email.lower()
    try:
        with psycopg.connect(row_factory=dict_row) as conn:
            opcion = conn.execute("""SELECT id FROM salvabolsa.opciones_recordatorio
                WHERE minutos=30 AND activa FOR SHARE""").fetchone()
            if opcion is None:
                raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró el recordatorio inicial.")
            usuario = conn.execute("""INSERT INTO salvabolsa.usuarios
                (email,nombre,telefono,password_hash,rol,estado)
                VALUES (%s,%s,%s,%s,'VECINO','PENDIENTE') RETURNING *""",
                                   (email, datos.nombre, datos.telefono, hash_clave(datos.password))).fetchone()
            uid = usuario["id"]
            conn.execute("""INSERT INTO salvabolsa.vecinos (id,comuna,barrio,recordatorio_id)
                VALUES (%s,%s,%s,%s)""", (uid, COMUNAS[datos.comuna], datos.barrio, opcion["id"]))
            for canal in ("EMAIL", "PUSH"):
                conn.execute("""INSERT INTO salvabolsa.preferencias_canal
                    (usuario_id,canal,habilitado) VALUES (%s,%s,true)""", (uid, canal))
            for tipo in ("TERMINOS", "PRIVACIDAD"):
                conn.execute("""INSERT INTO salvabolsa.consentimientos
                    (usuario_id,tipo,version_documento) VALUES (%s,%s,%s)""", (uid, tipo, VERSION_DOCUMENTO))
            envio = correo_cuenta.emitir_token(conn, uid, "VERIFICAR_EMAIL", VIGENCIA_VERIFICACION)
            auditoria.registrar(conn, actor_tipo="SISTEMA", accion="CUENTA_CREADA",
                                entidad="usuarios", entidad_id=uid, despues={"estado": "PENDIENTE"})
            respuesta = _respuesta(usuario)
    except UniqueViolation as error:
        if error.diag.constraint_name != "uq_usuarios_email":
            raise
        raise ErrorAPI(409, "EMAIL_YA_REGISTRADO", "El correo ya está registrado",
                       [{"campo": "email", "motivo": "Ya existe una cuenta con este correo",
                         "valor": email}]) from None
    _enviar(envio)
    return respuesta


def _verificar_email(conn, usuario):
    if usuario["estado"] == "PENDIENTE":
        conn.execute("UPDATE salvabolsa.usuarios SET estado='ACTIVA' WHERE id=%s", (usuario["id"],))
        auditoria.registrar(conn, actor_tipo="SISTEMA", accion="EMAIL_VERIFICADO",
                            entidad="usuarios", entidad_id=usuario["id"],
                            antes={"estado": "PENDIENTE"}, despues={"estado": "ACTIVA"})
        usuario = usuario | {"estado": "ACTIVA"}
    return usuario


def confirmar(token):
    manejadores = {"VERIFICAR_EMAIL": _verificar_email}
    huella = sha256(token.encode("utf-8")).digest()
    with psycopg.connect(row_factory=dict_row) as conn:
        referencia = conn.execute("SELECT usuario_id,proposito FROM salvabolsa.tokens_cuenta WHERE token_hash=%s",
                                  (huella,)).fetchone()
        if referencia is None or referencia["proposito"] not in manejadores:
            raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró el enlace.")
        # El mismo orden que emitir_token: usuario antes de sus tokens.
        usuario = conn.execute("SELECT * FROM salvabolsa.usuarios WHERE id=%s FOR UPDATE",
                               (referencia["usuario_id"],)).fetchone()
        fila = conn.execute("SELECT * FROM salvabolsa.tokens_cuenta WHERE token_hash=%s FOR UPDATE",
                            (huella,)).fetchone()
        if fila is None or usuario is None or usuario["estado"] == "ELIMINADA":
            raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró el enlace.")
        if fila["consumido_at"] is not None:
            raise ErrorAPI(409, "ENLACE_YA_USADO", "Este enlace ya fue utilizado; solicita uno nuevo")
        instante = reloj.ahora(conn)
        if instante >= fila["expira_at"]:
            raise ErrorAPI(422, "ENLACE_EXPIRADO", "El enlace ha expirado; solicita uno nuevo.")
        usuario = manejadores[fila["proposito"]](conn, usuario)
        conn.execute("UPDATE salvabolsa.tokens_cuenta SET consumido_at=%s WHERE id=%s", (instante, fila["id"]))
        return _respuesta(usuario)


def reenviar(email):
    envio = None
    with psycopg.connect(row_factory=dict_row) as conn:
        usuario = conn.execute("SELECT * FROM salvabolsa.usuarios WHERE email=%s FOR UPDATE",
                               (email.lower(),)).fetchone()
        if usuario is not None and usuario["estado"] == "PENDIENTE":
            envio = correo_cuenta.emitir_token(conn, usuario["id"], "VERIFICAR_EMAIL", VIGENCIA_VERIFICACION)
    _enviar(envio)
    return {"mensaje": MENSAJE_REENVIO}
