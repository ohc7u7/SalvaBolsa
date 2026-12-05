from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from app.nucleo.errores import ErrorAPI
from app.esquemas.finanzas import WebhookEventoTransferencia, WebhookTransferenciaAck
from app.servicios import eventos_pago, eventos_transferencia, reembolsos

router = APIRouter()

esquema_evento = eventos_pago.WebhookEventoPago.model_json_schema()
esquema_evento['properties']['moneda']['enum'] = ['CLP']


@router.post('/webhooks/pasarela/pagos', operation_id='recibirEventoPago', status_code=200,
             response_model=eventos_pago.WebhookAck, response_model_exclude_none=True,
             openapi_extra={
                 'security': [],
                 'parameters': [{'name': 'X-Gateway-Signature', 'in': 'header',
                                 'required': True, 'schema': {'type': 'string'}}],
                 'requestBody': {'required': True, 'content': {
                     'application/json': {'schema': esquema_evento}}}})
async def recibir_evento_pago(request: Request):
    cuerpo = await request.body()
    firmas = request.headers.getlist('X-Gateway-Signature')
    eventos_pago.verificar_firma(cuerpo, firmas[0] if len(firmas) == 1 else None)
    datos = eventos_pago.leer(cuerpo)
    try:
        respuesta = await run_in_threadpool(eventos_pago.procesar, datos)
    except ErrorAPI:
        raise
    except Exception:
        raise ErrorAPI(500, 'ERROR_INTERNO', 'No se pudo completar la solicitud.') from None
    try:
        await run_in_threadpool(reembolsos.enviar_pendientes, 1)
    except Exception:
        # El evento ya está confirmado; el proceso de reintentos retomará el envío.
        pass
    return respuesta


@router.post('/webhooks/pasarela/transferencias', operation_id='recibirEventoTransferencia', status_code=200,
             response_model=WebhookTransferenciaAck,
             openapi_extra={
                 'security': [],
                 'parameters': [{'name': 'X-Gateway-Signature', 'in': 'header',
                                 'required': True, 'schema': {'type': 'string'}}],
                 'requestBody': {'required': True, 'content': {
                     'application/json': {'schema': WebhookEventoTransferencia.model_json_schema()}}}})
async def recibir_evento_transferencia(request: Request):
    cuerpo = await request.body()
    firmas = request.headers.getlist('X-Gateway-Signature')
    eventos_pago.verificar_firma(cuerpo, firmas[0] if len(firmas) == 1 else None)
    datos = eventos_transferencia.leer(cuerpo)
    try:
        return await run_in_threadpool(eventos_transferencia.procesar, datos)
    except ErrorAPI:
        raise
    except Exception:
        raise ErrorAPI(500, 'ERROR_INTERNO', 'No se pudo completar la solicitud.') from None
