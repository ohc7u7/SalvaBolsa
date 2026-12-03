from typing import Annotated, Literal

import psycopg
from fastapi import APIRouter, Depends, Query
from psycopg.rows import dict_row

from .plantillas import Categoria
from .sesion import sesion_opcional
from .servicios import descubrir

router = APIRouter(tags=["Bolsas"])


@router.get("/publicaciones/cercanas", operation_id="descubrirPublicacionesCercanas")
def cercanas(claims=Depends(sesion_opcional),
             lat: Annotated[float | None, Query(ge=-90, le=90)] = None,
             lng: Annotated[float | None, Query(ge=-180, le=180)] = None,
             comuna: Literal["TEMUCO", "PADRE_LAS_CASAS"] | None = None,
             radioMetros: Annotated[int | None, Query(ge=100, le=30000)] = None,
             categorias: Annotated[list[Categoria] | None, Query()] = None,
             q: Annotated[str | None, Query(max_length=60)] = None,
             page: Annotated[int, Query(ge=0, le=2147483647)] = 0,
             size: Annotated[int, Query(ge=1, le=100)] = 20):
    with psycopg.connect(row_factory=dict_row) as conn:
        return descubrir.cercanas(conn, claims, lat, lng, comuna, radioMetros, categorias, q, page, size)
