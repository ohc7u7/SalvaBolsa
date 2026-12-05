from dataclasses import dataclass, field
from datetime import time
import re

import psycopg
from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row

from app.integraciones import correo, geocodificacion
from app.nucleo.errores import ErrorAPI
from . import auditoria, correo_cuenta, geo, registro, reloj, rut
from .claves import hash_clave


def _error(codigo, campo, motivo, valor, status=422):
    return ErrorAPI(status, codigo, motivo,
                    [{"campo": campo, "motivo": motivo, "valor": str(valor)}])


def _interno():
    return ErrorAPI(500, "ERROR_INTERNO", "No se pudo completar la solicitud.")


@dataclass(frozen=True)
class Bienvenida:
    email: str = field(repr=False)

    def enviar(self):
        correo.enviar(self.email, "Bienvenido a Salva Bolsa",
                      "Tu cuenta de comercio está activa. Ya puedes publicar bolsas.")


def _validar(datos):
    if not datos.aceptaTerminos:
        raise _error("TERMINOS_NO_ACEPTADOS", "aceptaTerminos",
                     "Debes aceptar los términos y la política de privacidad.", "false")
    registro.validar_password(datos.responsable.password)
    try:
        rut_normalizado = rut.normalizar(datos.rutComercial)
    except ValueError:
        raise _error("RUT_INVALIDO", "rutComercial",
                     "Dígito verificador no coincide (módulo 11)", datos.rutComercial) from None
    # Lectura sin transacción abierta durante la llamada al proveedor externo.
    with psycopg.connect(row_factory=dict_row, autocommit=True) as conn:
        politica = conn.execute("""SELECT regla_credencial_comercial
            FROM salvabolsa.politicas_negocio WHERE vigente_desde <= %s
            ORDER BY vigente_desde DESC, id LIMIT 1""", (reloj.ahora(conn),)).fetchone()
    if politica is None:
        raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró la política vigente.")
    try:
        valida = re.fullmatch(politica["regla_credencial_comercial"], datos.credencialHabilitante.numero)
    except re.error:
        raise _interno() from None
    if not valida:
        raise _error("CREDENCIAL_HABILITANTE_INVALIDA", "credencialHabilitante.numero",
                     "La credencial comercial no cumple el formato requerido", "********")
    local = datos.local
    horario = local.horarioHabitualRetiro
    if horario.inicio >= horario.fin:
        raise _error("VENTANA_INVALIDA", "local.horarioHabitualRetiro",
                     "El inicio debe ser anterior al fin.", f"{horario.inicio}-{horario.fin}")
    if horario.fin > local.horaCierre:
        raise _error("HORARIO_POSTERIOR_AL_CIERRE", "local.horarioHabitualRetiro.fin",
                     "El horario de retiro debe terminar a más tardar al cierre.", horario.fin)
    if local.comuna not in geo.COMUNAS:
        raise _error("FUERA_DE_ZONA_PILOTO", "local.comuna",
                     "Salva Bolsa opera solo en Temuco y Padre Las Casas", local.comuna)
    return rut_normalizado, geolocalizar(local.direccion, local.comuna, "local.direccion")


def geolocalizar(direccion, comuna, campo):
    try:
        ubicacion = geocodificacion.buscar(direccion, comuna)
    except geocodificacion.ErrorGeocodificacion:
        raise _interno() from None
    if ubicacion is None:
        raise _error("DIRECCION_NO_ENCONTRADA", campo, "Sin resultados de geolocalización", direccion)
    if (ubicacion.comuna not in (comuna, geo.comuna_bd(comuna))
            or not geo.en_zona(ubicacion.lat, ubicacion.lng)):
        raise _error("FUERA_DE_ZONA_PILOTO", campo, "Comuna geolocalizada fuera de zona", ubicacion.comuna)
    return ubicacion


def _rut_repetido(valor):
    return _error("RUT_YA_REGISTRADO", "rutComercial", "RUT con cuenta existente", valor, 409)


def registrar(datos):
    rut_normalizado, ubicacion = _validar(datos)
    responsable, local = datos.responsable, datos.local
    password_hash = hash_clave(responsable.password)
    with psycopg.connect(row_factory=dict_row) as conn:
        # Serializa altas del mismo RUT, incluso si aún no existe la fila.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                     ("registro_comercio:" + rut_normalizado,))
        if conn.execute("SELECT id FROM salvabolsa.comercios WHERE rut=%s",
                        (rut_normalizado,)).fetchone() is not None:
            raise _rut_repetido(rut_normalizado)
        try:
            # Savepoint: ante unicidad, consultar el RUT tras revertir todas las escrituras.
            with conn.transaction():
                usuario = conn.execute("""INSERT INTO salvabolsa.usuarios
                    (email,nombre,telefono,password_hash,rol,estado)
                    VALUES (%s,%s,%s,%s,'COMERCIO','ACTIVA') RETURNING id,creado_at""",
                    (responsable.email, responsable.nombre, responsable.telefono, password_hash)).fetchone()
                uid = usuario["id"]
                comercio = conn.execute("""INSERT INTO salvabolsa.comercios
                    (usuario_id,rut,credencial_comercial,nombre,direccion,comuna,telefono,
                     latitud,longitud,cierre_habitual,retiro_inicio_habitual,retiro_fin_habitual)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                    (uid, rut_normalizado, datos.credencialHabilitante.numero, local.nombreComercial,
                     local.direccion, geo.comuna_bd(local.comuna), local.telefonoContacto,
                     ubicacion.lat, ubicacion.lng, time.fromisoformat(local.horaCierre),
                     time.fromisoformat(local.horarioHabitualRetiro.inicio),
                     time.fromisoformat(local.horarioHabitualRetiro.fin))).fetchone()
                for canal in ("EMAIL", "PUSH"):
                    conn.execute("""INSERT INTO salvabolsa.preferencias_canal
                        (usuario_id,canal,habilitado) VALUES (%s,%s,true)""", (uid, canal))
                for tipo in ("TERMINOS", "PRIVACIDAD"):
                    conn.execute("""INSERT INTO salvabolsa.consentimientos
                        (usuario_id,tipo,version_documento) VALUES (%s,%s,%s)""",
                        (uid, tipo, registro.VERSION_DOCUMENTO))
                auditoria.registrar(conn, actor_tipo="SISTEMA", accion="CUENTA_CREADA",
                                    entidad="usuarios", entidad_id=uid, despues={"estado": "ACTIVA"})
                respuesta = {"usuarioId": uid, "comercioId": comercio["id"], "rol": "COMERCIANTE",
                             "estado": "ACTIVA", "nombreComercial": local.nombreComercial,
                             "comuna": local.comuna, "ubicacion": {"lat": ubicacion.lat, "lng": ubicacion.lng},
                             "creadoEn": usuario["creado_at"].astimezone(reloj.SANTIAGO)}
        except UniqueViolation as error:
            if error.diag.constraint_name not in {"uq_comercios_rut", "uq_usuarios_email"}:
                raise
            if (error.diag.constraint_name == "uq_comercios_rut"
                    or conn.execute("SELECT id FROM salvabolsa.comercios WHERE rut=%s",
                                    (rut_normalizado,)).fetchone() is not None):
                raise _rut_repetido(rut_normalizado) from None
            raise _error("EMAIL_YA_REGISTRADO", "responsable.email",
                         "Ya existe una cuenta con este correo", responsable.email, 409) from None
    correo_cuenta.enviar_seguro(Bienvenida(responsable.email))
    return respuesta
