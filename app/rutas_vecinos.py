from typing import Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends
from psycopg.rows import dict_row
from pydantic import BaseModel

from .cambios_perfil import CambiosPerfil, PreferenciasVecino

from .nucleo.errores import ErrorAPI
from .nucleo.sesion import vecino_actual

router = APIRouter(prefix="/vecinos", tags=["Auth"])


class PerfilVecino(BaseModel):
    usuarioId: UUID
    nombre: str
    email: str
    telefono: str
    comuna: Literal["TEMUCO", "PADRE_LAS_CASAS"]
    barrio: str | None = None
    estado: Literal["ACTIVA", "PENDIENTE_VERIFICACION", "BLOQUEADA_TEMPORAL"]
    preferencias: PreferenciasVecino
    emailPendienteVerificacion: str | None = None


@router.get("/me", operation_id="obtenerPerfilVecino", response_model=PerfilVecino,
            response_model_exclude_none=True)
def obtener_perfil(usuario: UUID = Depends(vecino_actual)):
    with psycopg.connect(row_factory=dict_row) as conn:
        return leer_perfil(conn, usuario)


def leer_perfil(conn, usuario):
    fila = conn.execute("""
        SELECT u.id AS "usuarioId", u.nombre, u.email, u.telefono, u.estado,
               v.comuna, v.barrio, r.minutos,
               ARRAY(SELECT c.canal FROM salvabolsa.preferencias_canal c
                     WHERE c.usuario_id=u.id AND c.habilitado ORDER BY c.canal) AS canales,
               (SELECT t.email_destino FROM salvabolsa.tokens_cuenta t
                WHERE t.usuario_id=u.id AND t.proposito='CAMBIAR_EMAIL'
                  AND t.consumido_at IS NULL AND t.expira_at > now()
                ORDER BY t.creado_at DESC, t.id LIMIT 1) AS "emailPendienteVerificacion"
          FROM salvabolsa.vecinos v JOIN salvabolsa.usuarios u ON u.id=v.id
          JOIN salvabolsa.opciones_recordatorio r ON r.id=v.recordatorio_id
         WHERE u.id=%s AND u.estado <> 'ELIMINADA'
    """, (usuario,)).fetchone()
    if fila is None:
        raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró el perfil.")
    fila["comuna"] = {"Temuco": "TEMUCO", "Padre Las Casas": "PADRE_LAS_CASAS"}[fila["comuna"]]
    fila["estado"] = {"ACTIVA": "ACTIVA", "PENDIENTE": "PENDIENTE_VERIFICACION",
                      "BLOQUEADA": "BLOQUEADA_TEMPORAL"}[fila["estado"]]
    fila["preferencias"] = PreferenciasVecino(anticipacionRecordatorioMin=fila.pop("minutos"),
                                              canales=fila.pop("canales"))
    return PerfilVecino(**fila)


@router.patch("/me", operation_id="actualizarPerfilVecino", response_model=PerfilVecino,
              response_model_exclude_none=True)
def actualizar_perfil(datos: CambiosPerfil, usuario: UUID = Depends(vecino_actual)):
    comunas = {"TEMUCO": "Temuco", "PADRE_LAS_CASAS": "Padre Las Casas"}
    if datos.comuna is not None and datos.comuna not in comunas:
        raise ErrorAPI(422, "FUERA_DE_ZONA_PILOTO", "Elige Temuco o Padre Las Casas.")

    with psycopg.connect(row_factory=dict_row) as conn:
        cuenta = conn.execute("""
            SELECT u.email FROM salvabolsa.usuarios u JOIN salvabolsa.vecinos v ON v.id=u.id
            WHERE u.id=%s AND u.estado <> 'ELIMINADA' FOR UPDATE OF u
        """, (usuario,)).fetchone()
        if cuenta is None:
            raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró el perfil.")

        if datos.email and datos.email.lower() != cuenta["email"]:
            verificar_cambio_correo(conn, usuario, datos.email.lower())

        conn.execute("""
            UPDATE salvabolsa.usuarios SET nombre=COALESCE(%s,nombre), telefono=COALESCE(%s,telefono)
            WHERE id=%s
        """, (datos.nombre, datos.telefono, usuario))
        conn.execute("""
            UPDATE salvabolsa.vecinos SET comuna=COALESCE(%s,comuna), barrio=COALESCE(%s,barrio)
            WHERE id=%s
        """, (comunas.get(datos.comuna), datos.barrio, usuario))
        if datos.preferencias is not None:
            guardar_preferencias(conn, usuario, datos.preferencias)
        return leer_perfil(conn, usuario)


def guardar_preferencias(conn, usuario, preferencias):
    opcion = conn.execute("""
        SELECT id FROM salvabolsa.opciones_recordatorio WHERE minutos=%s AND activa FOR SHARE
    """, (preferencias.anticipacionRecordatorioMin,)).fetchone()
    if opcion is None:
        raise ErrorAPI(422, "VALIDACION_ESQUEMA", "Selecciona un recordatorio habilitado.")
    conn.execute("UPDATE salvabolsa.vecinos SET recordatorio_id=%s WHERE id=%s", (opcion["id"], usuario))
    conn.execute("UPDATE salvabolsa.preferencias_canal SET habilitado=false WHERE usuario_id=%s", (usuario,))
    for canal in preferencias.canales:
        conn.execute("""
            INSERT INTO salvabolsa.preferencias_canal(usuario_id,canal,habilitado) VALUES (%s,%s,true)
            ON CONFLICT (usuario_id,canal) DO UPDATE SET habilitado=true
        """, (usuario, canal))


def verificar_cambio_correo(conn, usuario, correo):
    ocupada = conn.execute("SELECT id FROM salvabolsa.usuarios WHERE email=%s", (correo,)).fetchone()
    if ocupada:
        raise ErrorAPI(409, "EMAIL_YA_REGISTRADO", "El correo ya está registrado.")
    pendiente = conn.execute("""
        SELECT email_destino FROM salvabolsa.tokens_cuenta
        WHERE usuario_id=%s AND proposito='CAMBIAR_EMAIL' AND consumido_at IS NULL AND expira_at > now()
        ORDER BY creado_at DESC, id LIMIT 1
    """, (usuario,)).fetchone()
    if pendiente and pendiente["email_destino"] == correo:
        return
    # El emisor compartido debe generar el enlace y entregarlo al nuevo correo.
    raise ErrorAPI(500, "ERROR_INTERNO", "La verificación del nuevo correo no está disponible.")
