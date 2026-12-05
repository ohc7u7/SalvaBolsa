from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Query
from psycopg.rows import dict_row

from ..esquemas.rescates import Estado, MetricasVecino
from ..nucleo.sesion import vecino_actual
from ..servicios import compras_pagos
from ..servicios.pedidos import obtener_pedido


router = APIRouter(prefix="/vecinos/me")


@router.get("/metricas", operation_id="obtenerMetricasVecino", response_model=MetricasVecino)
def metricas(usuario: UUID = Depends(vecino_actual)):
    return compras_pagos.metricas(usuario)


def pagina_int32(esquema):
    # El contrato expresa el límite superior mediante el formato int32.
    esquema.pop("maximum", None)
    esquema["format"] = "int32"


@router.get("/pedidos", operation_id="listarMisRescates")
def pedidos(usuario: UUID = Depends(vecino_actual), grupo: Literal["TODOS", "ACTIVOS", "HISTORIAL"] = "TODOS",
            estado: Annotated[list[Estado] | None, Query()] = None,
            page: Annotated[int, Query(ge=0, le=2147483647, json_schema_extra=pagina_int32)] = 0,
            size: Annotated[int, Query(ge=1, le=100, json_schema_extra={"format": "int32"})] = 20):
    return compras_pagos.pedidos(usuario, grupo, estado, page, size)


@router.get("/pedidos/{pedidoId}", operation_id="obtenerPedidoVecino")
def detalle_pedido(pedidoId: UUID, usuario: UUID = Depends(vecino_actual)):
    with psycopg.connect(row_factory=dict_row, options=r"-c default_transaction_isolation=repeatable\ read") as conn:
        return obtener_pedido(conn, usuario, pedidoId)
