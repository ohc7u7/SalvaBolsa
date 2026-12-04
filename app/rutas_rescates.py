from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends
from psycopg.rows import dict_row

from .nucleo.sesion import vecino_actual
from .servicios.pedidos import obtener_pedido

router = APIRouter(prefix="/vecinos/me")


@router.get("/pedidos/{pedidoId}", operation_id="obtenerPedidoVecino")
def detalle_pedido(pedidoId: UUID, usuario: UUID = Depends(vecino_actual)):
    with psycopg.connect(row_factory=dict_row, options=r"-c default_transaction_isolation=repeatable\ read") as conn:
        return obtener_pedido(conn, usuario, pedidoId)
