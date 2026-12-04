from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Query
from psycopg.rows import dict_row
from pydantic import BaseModel

from .historial import movimientos_de_pagina, pagina_de_pedidos
from .sesion import vecino_actual
from .servicios.pedidos import obtener_pedido
from .vista_pedido import presentar_pedido

router = APIRouter(prefix="/vecinos/me")


class MetricasVecino(BaseModel):
    bolsasRescatadas: int
    ahorroAcumulado: int


@router.get("/metricas", operation_id="obtenerMetricasVecino", response_model=MetricasVecino)
def metricas(usuario: UUID = Depends(vecino_actual)):
    with psycopg.connect(row_factory=dict_row) as conn:
        return conn.execute("""
            SELECT count(*) AS "bolsasRescatadas",
                   coalesce(sum(d.valor_minimo_clp - d.precio_clp), 0) AS "ahorroAcumulado"
            FROM salvabolsa.pedidos p JOIN salvabolsa.detalles_pedido d ON d.pedido_id=p.id
            WHERE p.vecino_id=%s AND p.estado='RETIRADO' AND d.quitado_at IS NULL
        """, (usuario,)).fetchone()


Estado = Literal["RESERVADA", "CONFIRMADA", "RETIRADA", "EXPIRADA_NO_SHOW", "ANULADA", "CANCELADA_REEMBOLSADA"]


@router.get("/pedidos", operation_id="listarMisRescates")
def pedidos(usuario: UUID = Depends(vecino_actual), grupo: Literal["TODOS", "ACTIVOS", "HISTORIAL"] = "TODOS",
            estado: Annotated[list[Estado] | None, Query()] = None,
            page: Annotated[int, Query(ge=0, le=2147483647)] = 0,
            size: Annotated[int, Query(ge=1, le=100)] = 20):
    with psycopg.connect(row_factory=dict_row, options=r"-c default_transaction_isolation=repeatable\ read") as conn:
        filas, total = pagina_de_pedidos(conn, usuario, grupo, estado or [], page, size)
        ids = [fila["id"] for fila in filas]
        detalles, pagos, devoluciones = movimientos_de_pagina(conn, usuario, ids)
        items = []
        for fila in filas:
            id_pedido = fila["id"]
            items.append(presentar_pedido(fila, detalles.get(id_pedido, []), pagos.get(id_pedido, []),
                                          devoluciones.get(id_pedido, [])))
    return {"items": items, "meta": {"page": page, "size": size, "totalItems": total,
                                     "totalPages": (total + size - 1) // size}}


@router.get("/pedidos/{pedidoId}", operation_id="obtenerPedidoVecino")
def detalle_pedido(pedidoId: UUID, usuario: UUID = Depends(vecino_actual)):
    with psycopg.connect(row_factory=dict_row, options=r"-c default_transaction_isolation=repeatable\ read") as conn:
        return obtener_pedido(conn, usuario, pedidoId)
