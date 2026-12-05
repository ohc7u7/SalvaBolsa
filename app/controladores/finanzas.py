from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import APIRouter, BackgroundTasks, Depends, Query
from psycopg.rows import dict_row

from ..esquemas.finanzas import ErrorResponse, PaginaRetirosFondos, RetiroFondos, SolicitudRetiroFondosRequest
from ..servicios import idempotencia, retiros_fondos
from ..nucleo.sesion import comercio_actual

ERRORES = {codigo: {'model': ErrorResponse, 'description': descripcion} for codigo, descripcion in {
    400: 'Error de validación de esquema (tipos, formatos, campos requeridos).',
    401: 'No autenticado, token inválido o expirado, o credencial de servicio inválida.',
    403: 'Permisos insuficientes.', 404: 'Recurso no encontrado.',
    409: 'Conflicto con el estado actual del recurso.',
    422: 'La solicitud incumple una regla de negocio.', 500: 'Error interno del servidor.',
}.items()}
router = APIRouter(prefix='/comercios/me/finanzas/retiros-fondos', tags=['Finanzas'], responses=ERRORES)


@router.get('', operation_id='listarRetirosFondos', response_model=PaginaRetirosFondos,
            response_model_exclude_none=True)
def listar(comercio: UUID = Depends(comercio_actual),
           page: Annotated[int, Query(ge=0, json_schema_extra={'format': 'int32'})] = 0,
           size: Annotated[int, Query(ge=1, le=100, json_schema_extra={'format': 'int32'})] = 20):
    with psycopg.connect(row_factory=dict_row, options=r'-c default_transaction_isolation=repeatable\ read') as conn:
        return retiros_fondos.listar(conn, comercio, page, size)


def enviar(identificador):
    try:
        retiros_fondos.enviar_uno(identificador)
    except Exception:
        # La solicitud ya está confirmada; el planificador recupera el envío.
        retiros_fondos.logger.error('No se pudo enviar un retiro de fondos.')


@router.post('', operation_id='solicitarRetiroFondos', status_code=201, response_model=RetiroFondos,
             response_model_exclude_none=True, openapi_extra=idempotencia.OPENAPI_CLAVE_OBLIGATORIA,
             responses={
                 201: {'headers': {'X-Idempotency-Replayed': {'schema': {'type': 'boolean'},
                       'description': 'Indica que se devolvió la respuesta de una solicitud previa.'}}},
                 409: {'model': ErrorResponse, 'description': 'Ya existe una solicitud en curso (RF-15 A4).'},
                 422: {'model': ErrorResponse, 'description': 'Saldo bajo el umbral o sin cuenta de abono.'},
                 503: {'model': ErrorResponse, 'description': 'Servicio temporalmente no disponible.'},
             })
def solicitar(datos: SolicitudRetiroFondosRequest, tareas: BackgroundTasks,
              comercio: UUID = Depends(comercio_actual), clave: UUID = Depends(idempotencia.clave_obligatoria)):
    with psycopg.connect(row_factory=dict_row) as conn:
        respuesta = retiros_fondos.solicitar(conn, comercio, datos, clave)
    if not respuesta.repetida:
        tareas.add_task(enviar, UUID(respuesta.cuerpo['retiroFondosId']))
    return idempotencia.a_json(respuesta)


@router.get('/{retiroFondosId}', operation_id='obtenerRetiroFondos', response_model=RetiroFondos,
            response_model_exclude_none=True)
def obtener(retiroFondosId: UUID, comercio: UUID = Depends(comercio_actual)):
    with psycopg.connect(row_factory=dict_row, options=r'-c default_transaction_isolation=repeatable\ read') as conn:
        return retiros_fondos.obtener(conn, comercio, retiroFondosId)
