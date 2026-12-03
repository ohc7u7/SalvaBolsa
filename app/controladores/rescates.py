from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from ..esquemas.rescates import Estado, MetricasVecino
from ..nucleo.sesion import vecino_actual
from ..servicios import compras_pagos


router = APIRouter(prefix="/vecinos/me")


@router.get("/metricas", operation_id="obtenerMetricasVecino", response_model=MetricasVecino)
def metricas(usuario: UUID = Depends(vecino_actual)):
    return compras_pagos.metricas(usuario)


@router.get("/pedidos", operation_id="listarMisRescates")
def pedidos(usuario: UUID = Depends(vecino_actual), grupo: Literal["TODOS", "ACTIVOS", "HISTORIAL"] = "TODOS",
            estado: Annotated[list[Estado] | None, Query()] = None,
            page: Annotated[int, Query(ge=0, le=2147483647)] = 0,
            size: Annotated[int, Query(ge=1, le=100)] = 20):
    return compras_pagos.pedidos(usuario, grupo, estado, page, size)
