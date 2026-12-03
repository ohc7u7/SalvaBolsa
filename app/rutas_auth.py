from fastapi import APIRouter, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials

from .esquemas_auth import LoginRequest, RefreshRequest, TokenResponse
from .sesion import ErrorAPI, sesion_verificada
from .servicios import sesiones
from .servicios import registro, correo_cuenta
from .esquemas_auth import (RegistroVecinoRequest, TokenEnlaceRequest, EmailRequest,
                            CuentaRegistrada, MensajeGenerico)


def autorizacion_opcional(request: Request):
    valor = request.headers.get("Authorization")
    if valor is None:
        return
    esquema, separador, credencial = valor.partition(" ")
    if esquema.lower() != "bearer" or not separador or not credencial.strip():
        raise ErrorAPI(401, "CREDENCIALES_INVALIDAS", "La credencial no es válida.")
    return sesion_verificada(HTTPAuthorizationCredentials(scheme=esquema, credentials=credencial))


router = APIRouter(prefix="/auth", tags=["Auth"])


@router.post("/registro/vecino", operation_id="registrarVecino", status_code=201,
             response_model=CuentaRegistrada)
def registrar_vecino(datos: RegistroVecinoRequest, claims=Depends(autorizacion_opcional)):
    if claims is not None:
        raise ErrorAPI(403, "SESION_YA_INICIADA", "Ya existe una sesión iniciada.")
    return registro.registrar_vecino(datos)


@router.post("/verificacion-email/confirmar", operation_id="confirmarVerificacionEmail",
             response_model=CuentaRegistrada, dependencies=[Depends(autorizacion_opcional)])
def confirmar_verificacion_email(datos: TokenEnlaceRequest):
    return correo_cuenta.confirmar(datos.token)


@router.post("/verificacion-email/reenviar", operation_id="reenviarVerificacionEmail",
             status_code=202, response_model=MensajeGenerico,
             dependencies=[Depends(autorizacion_opcional)])
def reenviar_verificacion_email(datos: EmailRequest):
    return correo_cuenta.reenviar(datos.email)


@router.post("/login", operation_id="iniciarSesion", response_model=TokenResponse,
             response_model_exclude_none=True, dependencies=[Depends(autorizacion_opcional)])
def iniciar_sesion(datos: LoginRequest):
    return sesiones.iniciar_sesion(datos.email, datos.password)


@router.post("/refresh", operation_id="renovarSesion", response_model=TokenResponse,
             response_model_exclude_none=True, dependencies=[Depends(autorizacion_opcional)])
def renovar_sesion(datos: RefreshRequest):
    return sesiones.renovar_sesion(datos.refreshToken)


@router.post("/logout", operation_id="cerrarSesion", status_code=204)
def cerrar_sesion(claims: dict = Depends(sesion_verificada)):
    sesiones.cerrar_sesion(claims["sid"], claims["sub"])
    return Response(status_code=204)
