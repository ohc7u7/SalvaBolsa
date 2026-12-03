from ..esquemas.perfil import PerfilVecino, PreferenciasVecino
from ..nucleo.conexion import conexion
from ..nucleo.errores import ErrorAPI
from ..repositorios import perfiles


def leer_perfil(conn, usuario):
    fila = perfiles.consultar(conn, usuario)
    if fila is None:
        raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró el perfil.")
    fila["comuna"] = {"Temuco": "TEMUCO", "Padre Las Casas": "PADRE_LAS_CASAS"}[fila["comuna"]]
    fila["estado"] = {"ACTIVA": "ACTIVA", "PENDIENTE": "PENDIENTE_VERIFICACION",
                      "BLOQUEADA": "BLOQUEADA_TEMPORAL"}[fila["estado"]]
    fila["preferencias"] = PreferenciasVecino(anticipacionRecordatorioMin=fila.pop("minutos"),
                                              canales=fila.pop("canales"))
    return PerfilVecino(**fila)


def obtener_perfil(usuario):
    with conexion() as conn:
        return leer_perfil(conn, usuario)


def actualizar_perfil(datos, usuario):
    comunas = {"TEMUCO": "Temuco", "PADRE_LAS_CASAS": "Padre Las Casas"}
    if datos.comuna is not None and datos.comuna not in comunas:
        raise ErrorAPI(422, "FUERA_DE_ZONA_PILOTO", "Elige Temuco o Padre Las Casas.")

    with conexion() as conn:
        cuenta = perfiles.bloquear_cuenta(conn, usuario)
        if cuenta is None:
            raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró el perfil.")

        if datos.email and datos.email.lower() != cuenta["email"]:
            verificar_cambio_correo(conn, usuario, datos.email.lower())

        perfiles.actualizar_contacto(conn, usuario, datos.nombre, datos.telefono)
        perfiles.actualizar_ubicacion(conn, usuario, comunas.get(datos.comuna), datos.barrio)
        if datos.preferencias is not None:
            guardar_preferencias(conn, usuario, datos.preferencias)
        return leer_perfil(conn, usuario)


def guardar_preferencias(conn, usuario, preferencias):
    opcion = perfiles.recordatorio_activo(conn, preferencias.anticipacionRecordatorioMin)
    if opcion is None:
        raise ErrorAPI(422, "VALIDACION_ESQUEMA", "Selecciona un recordatorio habilitado.")
    perfiles.elegir_recordatorio(conn, usuario, opcion["id"])
    perfiles.desactivar_canales(conn, usuario)
    for canal in preferencias.canales:
        perfiles.activar_canal(conn, usuario, canal)


def verificar_cambio_correo(conn, usuario, correo):
    ocupada = perfiles.cuenta_por_correo(conn, correo)
    if ocupada:
        raise ErrorAPI(409, "EMAIL_YA_REGISTRADO", "El correo ya está registrado.")
    pendiente = perfiles.correo_pendiente(conn, usuario)
    if pendiente and pendiente["email_destino"] == correo:
        return
    # El emisor compartido debe generar el enlace y entregarlo al nuevo correo.
    raise ErrorAPI(500, "ERROR_INTERNO", "La verificación del nuevo correo no está disponible.")
