"""Eventos de transferencias al comercio: firmados, idempotentes y con efecto en una transacción."""
from pydantic import ValidationError

from app.esquemas.finanzas import WebhookEventoTransferencia
from app.nucleo.errores import ErrorAPI


def leer(cuerpo):
    try:
        return WebhookEventoTransferencia.model_validate_json(cuerpo)
    except ValidationError:
        raise ErrorAPI(400, 'VALIDACION_ESQUEMA', 'Forma del evento inválida.') from None
