from uuid import UUID

from fastapi import APIRouter, Depends

from ..esquemas.pago import IniciarPagoRequest, SesionPago
from ..servicios import idempotencia, pagos
from ..nucleo.sesion import vecino_actual

router = APIRouter(prefix='/vecinos/me/pedidos', tags=['Reservas y Pagos'])


@router.post('/{pedidoId}/pago', operation_id='iniciarPago', status_code=201,
             response_model=SesionPago, openapi_extra=idempotencia.OPENAPI_CLAVE_OBLIGATORIA)
def iniciar_pago(pedidoId: UUID, datos: IniciarPagoRequest,
                 vecino: UUID = Depends(vecino_actual),
                 clave: UUID = Depends(idempotencia.clave_obligatoria)):
    return idempotencia.a_json(pagos.iniciar(vecino, pedidoId, datos, clave))
