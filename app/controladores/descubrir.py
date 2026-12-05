from typing import Annotated, Literal

from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Query
from psycopg.rows import dict_row

from ..esquemas.plantillas import Categoria
from ..nucleo.sesion import sesion_opcional
from ..servicios import descubrir, detalle_publicacion

router = APIRouter(tags=["Bolsas"])


@router.get("/publicaciones/cercanas", operation_id="descubrirPublicacionesCercanas")
def cercanas(claims=Depends(sesion_opcional),
             lat: Annotated[float | None, Query(ge=-90, le=90, json_schema_extra={"format": "double"})] = None,
             lng: Annotated[float | None, Query(ge=-180, le=180, json_schema_extra={"format": "double"})] = None,
             comuna: Literal["TEMUCO", "PADRE_LAS_CASAS"] | None = None,
             radioMetros: Annotated[int | None, Query(ge=100, le=30000, json_schema_extra={"format": "int32"})] = None,
             categorias: Annotated[list[Categoria] | None, Query()] = None,
             q: Annotated[str | None, Query(max_length=60)] = None,
             page: Annotated[int, Query(ge=0, le=2147483647, json_schema_extra=lambda s: (s.pop("maximum", None), s.update(format="int32")))] = 0,
             size: Annotated[int, Query(ge=1, le=100, json_schema_extra={"format": "int32"})] = 20):
    with psycopg.connect(row_factory=dict_row) as conn:
        return descubrir.cercanas(conn, claims, lat, lng, comuna, radioMetros, categorias, q, page, size)


@router.get("/publicaciones/{publicacionId}", operation_id="obtenerDetallePublicacion")
def detalle(publicacionId: UUID, claims=Depends(sesion_opcional),
            lat: Annotated[float | None, Query(json_schema_extra={"format": "double"})] = None,
            lng: Annotated[float | None, Query(json_schema_extra={"format": "double"})] = None,
            comuna: Literal["TEMUCO", "PADRE_LAS_CASAS"] | None = None):
    return detalle_publicacion.obtener(publicacionId, claims, lat, lng, comuna)
