from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg
from fastapi import APIRouter, Depends
from psycopg.rows import dict_row
from pydantic import BaseModel

from .nucleo.errores import ErrorAPI
from .nucleo.sesion import comercio_actual

router = APIRouter(tags=["Bolsas"])
SANTIAGO = ZoneInfo("America/Santiago")


class DatosBorrador(BaseModel):
    plantillaId: UUID
    cantidad: int
    precioRemate: int
    valorMinimoGarantizado: int
    ventanaInicio: datetime
    ventanaFin: datetime


class BorradorSimilar(BaseModel):
    publicacionOrigenId: UUID
    borrador: DatosBorrador
    horarioValido: bool
    advertencias: list[str]


def horario_de_hoy(horario_original: datetime, ahora: datetime) -> datetime:
    hora_local = horario_original.astimezone(SANTIAGO).time()
    return datetime.combine(ahora.date(), hora_local, tzinfo=SANTIAGO)


@router.get("/comercios/me/publicaciones/{publicacionId}/similar",
            operation_id="obtenerBorradorSimilar", response_model=BorradorSimilar)
def obtener_borrador_similar(publicacionId: UUID, comercio: UUID = Depends(comercio_actual)):
    with psycopg.connect(row_factory=dict_row) as conn:
        origen = conn.execute("""
            SELECT comercio_id, plantilla_id, cantidad_inicial, precio_clp, valor_minimo_clp,
                   inicio_at, fin_at
              FROM salvabolsa.publicaciones WHERE id=%s
        """, (publicacionId,)).fetchone()
    if origen is None:
        raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró la publicación.")
    if origen["comercio_id"] != comercio:
        raise ErrorAPI(403, "RECURSO_AJENO", "La publicación pertenece a otro comercio.")

    return preparar_borrador(publicacionId, origen, datetime.now(SANTIAGO))


def preparar_borrador(publicacion_id, origen, ahora):
    inicio = horario_de_hoy(origen["inicio_at"], ahora)
    fin = horario_de_hoy(origen["fin_at"], ahora)
    vigente = ahora < fin
    return BorradorSimilar(
        publicacionOrigenId=publicacion_id,
        borrador=DatosBorrador(
            plantillaId=origen["plantilla_id"], cantidad=origen["cantidad_inicial"],
            precioRemate=origen["precio_clp"], valorMinimoGarantizado=origen["valor_minimo_clp"],
            ventanaInicio=inicio, ventanaFin=fin,
        ),
        horarioValido=vigente,
        advertencias=[] if vigente else ["El horario copiado ya terminó hoy; ingresa uno nuevo."],
    )
