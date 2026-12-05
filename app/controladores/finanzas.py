from datetime import date
from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import APIRouter, BackgroundTasks, Depends, Query
from psycopg.rows import dict_row
from pydantic import BeforeValidator

from ..esquemas.finanzas import (
    ErrorResponse, PaginaMovimientos, PaginaRetirosFondos, RESPUESTAS_ERROR, ResumenSemanal, RetiroFondos,
    Saldo, SolicitudRetiroFondosRequest, TipoMovimiento,
)
from ..esquemas.publicaciones import INT32_MAX
from ..nucleo.conexion import lectura_consistente
from ..nucleo.sesion import comercio_actual
from ..servicios import finanzas, idempotencia, retiros_fondos

router = APIRouter(prefix='/comercios/me/finanzas', tags=['Finanzas'], responses=RESPUESTAS_ERROR)


def fecha_local(valor):
    fecha = date.fromisoformat(valor)
    if fecha.isoformat() != valor:
        raise ValueError("Usa el formato AAAA-MM-DD.")
    return fecha


FechaLocal = Annotated[date, BeforeValidator(fecha_local)]


@router.get('/resumen-semanal', operation_id='obtenerResumenSemanal', response_model=ResumenSemanal)
def resumen_semanal(comercio: UUID = Depends(comercio_actual), fecha: FechaLocal | None = None):
    with lectura_consistente() as conn:
        return finanzas.resumen_semanal(conn, comercio, fecha)


@router.get('/saldo', operation_id='obtenerSaldo', response_model=Saldo, response_model_exclude_none=True)
def saldo(comercio: UUID = Depends(comercio_actual)):
    with lectura_consistente() as conn:
        return finanzas.saldo(conn, comercio)


@router.get('/movimientos', operation_id='listarMovimientos', response_model=PaginaMovimientos,
            response_model_exclude_none=True)
def listar_movimientos(
    comercio: UUID = Depends(comercio_actual), desde: FechaLocal | None = None, hasta: FechaLocal | None = None,
    tipo: TipoMovimiento | None = None,
    page: Annotated[int, Query(ge=0, le=INT32_MAX, json_schema_extra=lambda s: (
        s.pop('maximum', None), s.update(format='int32')))] = 0,
    size: Annotated[int, Query(ge=1, le=100, json_schema_extra={'format': 'int32'})] = 20,
):
    with lectura_consistente() as conn:
        return finanzas.listar_movimientos(conn, comercio, desde, hasta, tipo, page, size)


@router.get('/retiros-fondos', operation_id='listarRetirosFondos', response_model=PaginaRetirosFondos,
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


@router.post('/retiros-fondos', operation_id='solicitarRetiroFondos', status_code=201, response_model=RetiroFondos,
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


@router.get('/retiros-fondos/{retiroFondosId}', operation_id='obtenerRetiroFondos', response_model=RetiroFondos,
            response_model_exclude_none=True)
def obtener(retiroFondosId: UUID, comercio: UUID = Depends(comercio_actual)):
    with psycopg.connect(row_factory=dict_row, options=r'-c default_transaction_isolation=repeatable\ read') as conn:
        return retiros_fondos.obtener(conn, comercio, retiroFondosId)
