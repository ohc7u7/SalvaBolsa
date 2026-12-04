import re

import psycopg
from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row

from app.nucleo.errores import ErrorAPI
from . import auditoria, correo_cuenta
from .correo_cuenta import VIGENCIA_VERIFICACION, enviar_seguro, respuesta_cuenta_registrada
from .claves import hash_clave

VERSION_DOCUMENTO = "1.0"
COMUNAS = {"TEMUCO": "Temuco", "PADRE_LAS_CASAS": "Padre Las Casas"}


def _regla(codigo, mensaje, campo, valor):
    return ErrorAPI(422, codigo, mensaje,
                    [{"campo": campo, "motivo": mensaje, "valor": valor}])


def validar_password(password):
    if not (8 <= len(password) <= 72 and re.search(r"[A-Za-z]", password)
            and re.search(r"[0-9]", password)):
        raise _regla("PASSWORD_NO_CUMPLE", "La contraseña debe tener entre 8 y 72 caracteres con letras y números",
                     "password", "********")


def registrar_vecino(datos):
    if not datos.aceptaTerminos:
        raise _regla("TERMINOS_NO_ACEPTADOS", "Debes aceptar los términos y la política de privacidad.",
                     "aceptaTerminos", "false")
    if datos.comuna not in COMUNAS:
        raise _regla("FUERA_DE_ZONA_PILOTO", "Salva Bolsa opera solo en Temuco y Padre Las Casas",
                     "comuna", datos.comuna)
    validar_password(datos.password)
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
            respuesta = respuesta_cuenta_registrada(usuario)
    except UniqueViolation as error:
        if error.diag.constraint_name != "uq_usuarios_email":
            raise
        raise ErrorAPI(409, "EMAIL_YA_REGISTRADO", "El correo ya está registrado",
                       [{"campo": "email", "motivo": "Ya existe una cuenta con este correo",
                         "valor": email}]) from None
    enviar_seguro(envio)
    return respuesta
