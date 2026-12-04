from dataclasses import dataclass, field
from datetime import timedelta
from hashlib import sha256
from os import getenv
import logging
import secrets
from urllib.parse import urlencode
from uuid import UUID

import psycopg
from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row

from app.integraciones import correo
from app.nucleo.errores import ErrorAPI
from . import auditoria, reloj


VIGENCIA_VERIFICACION = timedelta(hours=24)
VIGENCIA_PASSWORD = timedelta(minutes=30)
MENSAJE_REENVIO = "Si el correo está registrado, recibirás un enlace en los próximos minutos"
logger = logging.getLogger(__name__)


def respuesta_cuenta_registrada(usuario):
    return {"usuarioId": usuario["id"], "email": usuario["email"],
            "rol": "VECINO" if usuario["rol"] == "VECINO" else "COMERCIANTE",
            "estado": {"PENDIENTE": "PENDIENTE_VERIFICACION", "ACTIVA": "ACTIVA",
                       "BLOQUEADA": "BLOQUEADA_TEMPORAL"}[usuario["estado"]],
            "creadoEn": usuario["creado_at"].astimezone(reloj.SANTIAGO)}


def enviar_seguro(envio):
    if envio is not None:
        try:
            envio.enviar()
        except Exception:
            logger.warning("No se pudo enviar el correo de cuenta.")


def verificar_email(conn, usuario):
    if usuario["estado"] == "PENDIENTE":
        conn.execute("UPDATE salvabolsa.usuarios SET estado='ACTIVA' WHERE id=%s", (usuario["id"],))
        auditoria.registrar(conn, actor_tipo="SISTEMA", accion="EMAIL_VERIFICADO",
                            entidad="usuarios", entidad_id=usuario["id"],
                            antes={"estado": "PENDIENTE"}, despues={"estado": "ACTIVA"})
        usuario = usuario | {"estado": "ACTIVA"}
    return usuario


@dataclass(frozen=True)
class EnvioPendiente:
    destinatario: str = field(repr=False)
    proposito: str
    token: str = field(repr=False)

    def enviar(self):
        ruta = "/restablecer-password" if self.proposito == "RESTABLECER_PASSWORD" else "/verificar-correo"
        enlace = getenv("SALVABOLSA_WEB_URL", "http://localhost:5173").rstrip("/") + ruta
        enlace += "?" + urlencode({"token": self.token})
        correo.enviar(self.destinatario, "Confirma tu solicitud en Salva Bolsa",
                      "Abre este enlace para confirmar tu solicitud:\n" + enlace)


def emitir_token(conn, usuario_id, proposito, vigencia, email_destino=None):
    prefijo = {"VERIFICAR_EMAIL": "vrf_", "CAMBIAR_EMAIL": "vrf_",
               "RESTABLECER_PASSWORD": "rst_"}[proposito]
    usuario = conn.execute("SELECT email FROM salvabolsa.usuarios WHERE id=%s FOR UPDATE",
                           (usuario_id,)).fetchone()
    instante = reloj.ahora(conn)
    token = prefijo + secrets.token_urlsafe(32)
    conn.execute("""UPDATE salvabolsa.tokens_cuenta SET consumido_at=%s
        WHERE usuario_id=%s AND proposito=%s AND consumido_at IS NULL""",
                 (instante, usuario_id, proposito))
    conn.execute("""INSERT INTO salvabolsa.tokens_cuenta
        (usuario_id, proposito, token_hash, email_destino, creado_at, expira_at)
        VALUES (%s,%s,%s,%s,%s,%s)""",
                 (usuario_id, proposito, sha256(token.encode("utf-8")).digest(),
                  email_destino, instante, instante + vigencia))
    return EnvioPendiente(email_destino or usuario["email"], proposito, token)


def _correo_libre(conn, usuario_id, email):
    if conn.execute("SELECT id FROM salvabolsa.usuarios WHERE email=%s AND id<>%s",
                    (email, usuario_id)).fetchone() is not None:
        raise ErrorAPI(409, "EMAIL_YA_REGISTRADO", "El correo ya está registrado")


def _auditar_cambio(conn, usuario, accion):
    auditoria.registrar(conn, actor_tipo=usuario["rol"], actor_usuario_id=usuario["id"],
                        accion=accion, entidad="usuarios", entidad_id=usuario["id"])


def solicitar_cambio_correo(conn, usuario_id: UUID, correo_nuevo: str) -> EnvioPendiente:
    """Usa la transacción del llamador; este envía únicamente después del commit."""
    email = correo_nuevo.lower()
    usuario = conn.execute("SELECT * FROM salvabolsa.usuarios WHERE id=%s FOR UPDATE",
                           (usuario_id,)).fetchone()
    if usuario is None or usuario["estado"] != "ACTIVA":
        raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró la cuenta.")
    if email == usuario["email"]:
        raise ErrorAPI(400, "VALIDACION_ESQUEMA", "Elige un correo diferente al actual.")
    _correo_libre(conn, usuario_id, email)
    envio = emitir_token(conn, usuario_id, "CAMBIAR_EMAIL", VIGENCIA_VERIFICACION, email)
    _auditar_cambio(conn, usuario, "CAMBIO_CORREO_SOLICITADO")
    return envio


def confirmar(token):
    huella = sha256(token.encode("utf-8")).digest()
    try:
        with psycopg.connect(row_factory=dict_row) as conn:
            referencia = conn.execute(
                "SELECT usuario_id,proposito FROM salvabolsa.tokens_cuenta WHERE token_hash=%s",
                (huella,)).fetchone()
            if referencia is None or referencia["proposito"] not in {"VERIFICAR_EMAIL", "CAMBIAR_EMAIL"}:
                raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró el enlace.")
            # Serializa solicitud, confirmación y reenvío: usuario antes de tokens.
            usuario = conn.execute("SELECT * FROM salvabolsa.usuarios WHERE id=%s FOR UPDATE",
                                   (referencia["usuario_id"],)).fetchone()
            fila = conn.execute("SELECT * FROM salvabolsa.tokens_cuenta WHERE token_hash=%s FOR UPDATE",
                                (huella,)).fetchone()
            if (fila is None or usuario is None or usuario["estado"] == "ELIMINADA"
                    or (referencia["proposito"] == "CAMBIAR_EMAIL" and usuario["estado"] != "ACTIVA")):
                raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró el enlace.")
            if fila["consumido_at"] is not None:
                raise ErrorAPI(409, "ENLACE_YA_USADO", "Este enlace ya fue utilizado; solicita uno nuevo")
            instante = reloj.ahora(conn)
            if instante >= fila["expira_at"]:
                raise ErrorAPI(422, "ENLACE_EXPIRADO", "El enlace ha expirado; solicita uno nuevo.")
            if fila["proposito"] == "CAMBIAR_EMAIL":
                email = fila["email_destino"].lower()
                _correo_libre(conn, usuario["id"], email)
                conn.execute("UPDATE salvabolsa.usuarios SET email=%s WHERE id=%s", (email, usuario["id"]))
                conn.execute("""UPDATE salvabolsa.tokens_cuenta SET consumido_at=%s
                    WHERE usuario_id=%s AND proposito='CAMBIAR_EMAIL' AND consumido_at IS NULL""",
                             (instante, usuario["id"]))
                _auditar_cambio(conn, usuario, "CAMBIO_CORREO_CONFIRMADO")
                usuario = usuario | {"email": email}
            else:
                usuario = verificar_email(conn, usuario)
                conn.execute("UPDATE salvabolsa.tokens_cuenta SET consumido_at=%s WHERE id=%s",
                             (instante, fila["id"]))
            respuesta = respuesta_cuenta_registrada(usuario)
    except UniqueViolation as error:
        if error.diag.constraint_name != "uq_usuarios_email":
            raise
        # La conexión ya revirtió: el enlace sigue disponible para un nuevo intento.
        raise ErrorAPI(409, "EMAIL_YA_REGISTRADO", "El correo ya está registrado") from None
    return respuesta


def reenviar(email):
    email = email.lower()
    envios = []
    with psycopg.connect(row_factory=dict_row) as conn:
        usuario = conn.execute("SELECT * FROM salvabolsa.usuarios WHERE email=%s",
                               (email,)).fetchone()
        if usuario is not None and usuario["estado"] == "PENDIENTE":
            usuario = conn.execute("SELECT * FROM salvabolsa.usuarios WHERE id=%s FOR UPDATE",
                                   (usuario["id"],)).fetchone()
            if usuario is not None and usuario["estado"] == "PENDIENTE":
                envios.append(emitir_token(conn, usuario["id"], "VERIFICAR_EMAIL", VIGENCIA_VERIFICACION))
        else:
            candidatos = conn.execute("""SELECT DISTINCT usuario_id FROM salvabolsa.tokens_cuenta
                WHERE proposito='CAMBIAR_EMAIL' AND email_destino=%s
                  AND consumido_at IS NULL AND expira_at > clock_timestamp()
                ORDER BY usuario_id""", (email,)).fetchall()
            for candidato in candidatos:
                usuario = conn.execute("SELECT * FROM salvabolsa.usuarios WHERE id=%s FOR UPDATE",
                                       (candidato["usuario_id"],)).fetchone()
                if usuario is None or usuario["estado"] != "ACTIVA":
                    continue
                pendiente = conn.execute("""SELECT id FROM salvabolsa.tokens_cuenta
                    WHERE usuario_id=%s AND proposito='CAMBIAR_EMAIL' AND email_destino=%s
                      AND consumido_at IS NULL AND expira_at > %s FOR UPDATE""",
                                         (usuario["id"], email, reloj.ahora(conn))).fetchone()
                if pendiente is not None:
                    envios.append(emitir_token(conn, usuario["id"], "CAMBIAR_EMAIL", VIGENCIA_VERIFICACION, email))
                    _auditar_cambio(conn, usuario, "CAMBIO_CORREO_SOLICITADO")
    for envio in envios:
        enviar_seguro(envio)
    return {"mensaje": MENSAJE_REENVIO}


def recuperar_password(email):
    envio = None
    with psycopg.connect(row_factory=dict_row) as conn:
        usuario = conn.execute("SELECT * FROM salvabolsa.usuarios WHERE email=%s FOR UPDATE",
                               (email.lower(),)).fetchone()
        if usuario is not None and usuario["estado"] in {"ACTIVA", "BLOQUEADA"}:
            envio = emitir_token(conn, usuario["id"], "RESTABLECER_PASSWORD", VIGENCIA_PASSWORD)
    enviar_seguro(envio)


def restablecer_password(token, password):
    from .claves import hash_clave
    from .registro import validar_password
    from .sesiones import revocar_todas

    validar_password(password)
    huella = sha256(token.encode("utf-8")).digest()
    with psycopg.connect(row_factory=dict_row) as conn:
        referencia = conn.execute(
            "SELECT usuario_id,proposito FROM salvabolsa.tokens_cuenta WHERE token_hash=%s",
            (huella,)).fetchone()
        if referencia is None or referencia["proposito"] != "RESTABLECER_PASSWORD":
            raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró el enlace.")
        # El mismo bloqueo serializa emisión, consumo y login con la clave anterior.
        usuario = conn.execute("SELECT * FROM salvabolsa.usuarios WHERE id=%s FOR UPDATE",
                               (referencia["usuario_id"],)).fetchone()
        fila = conn.execute("SELECT * FROM salvabolsa.tokens_cuenta WHERE token_hash=%s FOR UPDATE",
                            (huella,)).fetchone()
        if (usuario is None or usuario["estado"] not in {"ACTIVA", "BLOQUEADA"}
                or fila is None or fila["proposito"] != "RESTABLECER_PASSWORD"):
            raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró el enlace.")
        if fila["consumido_at"] is not None:
            raise ErrorAPI(409, "ENLACE_YA_USADO", "Este enlace ya fue utilizado; solicita uno nuevo")
        instante = reloj.ahora(conn)
        if instante >= fila["expira_at"]:
            raise ErrorAPI(422, "ENLACE_EXPIRADO", "El enlace ha expirado; solicita uno nuevo.")
        conn.execute("""UPDATE salvabolsa.usuarios SET password_hash=%s,
            estado='ACTIVA', fallos_login=0, bloqueado_hasta=NULL WHERE id=%s""",
                     (hash_clave(password), usuario["id"]))
        conn.execute("""UPDATE salvabolsa.tokens_cuenta SET consumido_at=%s
            WHERE usuario_id=%s AND proposito='RESTABLECER_PASSWORD' AND consumido_at IS NULL""",
                     (instante, usuario["id"]))
        revocar_todas(conn, usuario["id"], instante)
        _auditar_cambio(conn, usuario, "PASSWORD_RESTABLECIDA")
