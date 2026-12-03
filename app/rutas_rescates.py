from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends
from psycopg.rows import dict_row
from pydantic import BaseModel

from .sesion import vecino_actual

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
