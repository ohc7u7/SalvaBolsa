from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends
from psycopg.rows import dict_row

from ..esquemas.retiro import EntregaConfirmada, SolicitudValidacionRetiro, VerificacionRetiro
from ..servicios import idempotencia, retiros
from ..nucleo.errores import ErrorAPI
from ..nucleo.sesion import comercio_actual

router = APIRouter(prefix='/comercios/me/validaciones-retiro', tags=['Retiros'])


@router.post('', operation_id='verificarCredencialRetiro', response_model=VerificacionRetiro,
             response_model_exclude_none=True)
def verificar(datos: SolicitudValidacionRetiro, comercio: UUID = Depends(comercio_actual)):
    with psycopg.connect(row_factory=dict_row) as conn:
        resultado = retiros.verificar(conn, comercio, datos)
    # Los rechazos de negocio deben persistir antes de responder el error.
    if isinstance(resultado, ErrorAPI):
        raise resultado
    return resultado


@router.post('/{validacionId}/confirmar', operation_id='confirmarEntrega', response_model=EntregaConfirmada,
             openapi_extra=idempotencia.OPENAPI_CLAVE_OBLIGATORIA)
def confirmar(validacionId: UUID, comercio: UUID = Depends(comercio_actual),
              clave: UUID = Depends(idempotencia.clave_obligatoria)):
    with psycopg.connect(row_factory=dict_row) as conn:
        resultado = retiros.confirmar(conn, comercio, validacionId, clave)
    return idempotencia.a_json(resultado)
