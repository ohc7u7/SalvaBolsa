from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Response
from psycopg.rows import dict_row

from ..esquemas.credencial import CredencialRetiro
from ..servicios import credenciales
from ..nucleo.sesion import vecino_actual

router = APIRouter(prefix='/vecinos/me/pedidos', tags=['Retiros'])


@router.get('/{pedidoId}/credencial', operation_id='obtenerCredencialRetiro',
            response_model=CredencialRetiro, response_model_exclude_none=True)
def obtener_credencial(pedidoId: UUID, response: Response, vecino: UUID = Depends(vecino_actual)):
    with psycopg.connect(row_factory=dict_row) as conn:
        resultado = CredencialRetiro.model_validate(credenciales.obtener(conn, pedidoId, vecino))
    response.headers['Cache-Control'] = 'no-store'
    return resultado
