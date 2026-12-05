from fastapi import APIRouter, BackgroundTasks, Depends, Response

from ..esquemas.auth import LoginRequest, RefreshRequest, TokenResponse
from ..esquemas.auth import RestablecerPasswordRequest
from ..nucleo.errores import ErrorAPI
from ..nucleo.sesion import sesion_verificada, sesion_opcional as autorizacion_opcional
from ..servicios import sesiones
from ..servicios import registro, correo_cuenta
from ..servicios import registro_comercio
from ..esquemas.auth import RegistroComercioRequest, ComercioRegistrado
from ..esquemas.auth import (RegistroVecinoRequest, TokenEnlaceRequest, EmailRequest,
                            CuentaRegistrada, MensajeGenerico)


router = APIRouter(prefix="/auth", tags=["Auth"])


@router.post("/registro/comercio", operation_id="registrarComercio", status_code=201,
             response_model=ComercioRegistrado)
def registrar_comercio(datos: RegistroComercioRequest, claims=Depends(autorizacion_opcional)):
    if claims is not None:
        raise ErrorAPI(403, "SESION_YA_INICIADA", "Ya existe una sesión iniciada.")
    return registro_comercio.registrar(datos)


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
def reenviar_verificacion_email(datos: EmailRequest, background_tasks: BackgroundTasks):
    background_tasks.add_task(correo_cuenta.reenviar, datos.email)
    return {"mensaje": correo_cuenta.MENSAJE_REENVIO}


@router.post("/password/recuperacion", operation_id="solicitarRecuperacionPassword",
             status_code=202, response_model=MensajeGenerico,
             dependencies=[Depends(autorizacion_opcional)])
def solicitar_recuperacion_password(datos: EmailRequest, background_tasks: BackgroundTasks):
    background_tasks.add_task(correo_cuenta.recuperar_password, datos.email)
    return {"mensaje": correo_cuenta.MENSAJE_REENVIO}


@router.post("/password/restablecer", operation_id="restablecerPassword", status_code=204,
             dependencies=[Depends(autorizacion_opcional)])
def restablecer_password(datos: RestablecerPasswordRequest):
    correo_cuenta.restablecer_password(datos.token, datos.nuevaPassword)
    return Response(status_code=204)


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
