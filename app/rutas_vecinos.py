from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from .sesion import ErrorAPI, vecino_actual

router = APIRouter(prefix="/vecinos", tags=["Auth"])


class PreferenciasVecino(BaseModel):
    anticipacionRecordatorioMin: int
    canales: Annotated[list[Literal["EMAIL", "SMS", "PUSH"]], Field(min_length=1)]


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
