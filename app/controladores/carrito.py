from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Response
from psycopg.rows import dict_row

from ..esquemas.carrito import AgregarItemCarritoRequest, Carrito
from ..servicios import carrito, idempotencia
from ..nucleo.sesion import vecino_actual

router = APIRouter(prefix='/vecinos/me/carrito', tags=['Reservas y Pagos'])


@router.get('', operation_id='obtenerCarrito', response_model=Carrito, response_model_exclude_none=True)
def obtener_carrito(vecino: UUID = Depends(vecino_actual)):
    with psycopg.connect(row_factory=dict_row, options=r'-c default_transaction_isolation=repeatable\ read') as conn:
        return carrito.obtener(conn, vecino)


@router.delete('', operation_id='vaciarCarrito', status_code=204)
def vaciar_carrito(vecino: UUID = Depends(vecino_actual)):
    with psycopg.connect(row_factory=dict_row) as conn:
        carrito.vaciar(conn, vecino)
    return Response(status_code=204)


@router.post('/items', operation_id='agregarAlCarrito', status_code=201,
             response_model=Carrito, response_model_exclude_none=True,
             openapi_extra=idempotencia.OPENAPI_CLAVE_OBLIGATORIA)
def agregar_al_carrito(datos: AgregarItemCarritoRequest, vecino: UUID = Depends(vecino_actual),
                       clave: UUID = Depends(idempotencia.clave_obligatoria)):
    with psycopg.connect(row_factory=dict_row) as conn:
        respuesta = carrito.agregar(conn, vecino, datos, clave)
    return idempotencia.a_json(respuesta)


@router.delete('/items/{itemId}', operation_id='quitarDelCarrito',
               response_model=Carrito, response_model_exclude_none=True)
def quitar_del_carrito(itemId: UUID, vecino: UUID = Depends(vecino_actual)):
    with psycopg.connect(row_factory=dict_row) as conn:
        return carrito.quitar(conn, vecino, itemId)
