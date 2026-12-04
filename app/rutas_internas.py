import hmac
import os
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.security import APIKeyHeader
from pydantic import AwareDatetime, BaseModel

from app.servicios import vencimientos
from app.sesion import ErrorAPI

router = APIRouter(prefix='/internal/procesos')
clave_scheduler = APIKeyHeader(name='X-Scheduler-Key', scheme_name='schedulerKey', auto_error=False)


def autenticar(request: Request, clave=Depends(clave_scheduler)):
    secreto = os.getenv('SALVABOLSA_SCHEDULER_KEY')
    if not secreto:
        raise ErrorAPI(500, 'ERROR_INTERNO', 'No se pudo completar la solicitud.')
    if (clave is None or len(request.headers.getlist('X-Scheduler-Key')) != 1
            or not hmac.compare_digest(clave.encode('utf-8'), secreto.encode('utf-8'))):
        raise ErrorAPI(401, 'NO_AUTENTICADO', 'Credencial de servicio inválida.')


class ResultadoLiberacionRetenciones(BaseModel):
    ejecutadoEn: AwareDatetime
    pedidosAnulados: list[UUID]
    bolsasLiberadasDisponibles: int
    bolsasLiberadasExpiradas: int
    omitidosPorPagoConfirmado: int


class ResultadoExpiracionBolsas(BaseModel):
    ejecutadoEn: AwareDatetime
    publicacionesProcesadas: int
    bolsasExpiradas: int


def ejecutar(accion):
    try:
        return accion()
    except Exception:
        raise ErrorAPI(500, 'ERROR_INTERNO', 'No se pudo completar la solicitud.') from None


@router.post('/retenciones/liberar', operation_id='ejecutarLiberacionRetenciones',
             response_model=ResultadoLiberacionRetenciones, dependencies=[Depends(autenticar)])
def liberar_retenciones():
    return ejecutar(vencimientos.liberar_retenciones)


@router.post('/bolsas/expirar', operation_id='ejecutarExpiracionBolsas',
             response_model=ResultadoExpiracionBolsas, dependencies=[Depends(autenticar)])
def expirar_bolsas():
    return ejecutar(vencimientos.expirar_bolsas)
