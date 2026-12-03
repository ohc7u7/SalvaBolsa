from datetime import datetime
from os import getenv
from uuid import UUID

import jwt
from fastapi import Depends, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from zoneinfo import ZoneInfo

bearer = HTTPBearer(auto_error=False)


class ErrorAPI(Exception):
    def __init__(self, estado, codigo, mensaje, detalles=None, encabezados=None):
        self.estado = estado
        self.codigo = codigo
        self.mensaje = mensaje
        self.detalles = detalles if detalles is not None else []
        self.encabezados = encabezados


def respuesta_error(request: Request, error: ErrorAPI):
    return JSONResponse(status_code=error.estado, headers=error.encabezados, content={
        "code": error.codigo, "message": error.mensaje, "details": error.detalles,
        "timestamp": datetime.now(ZoneInfo("America/Santiago")).isoformat(),
    })


def esquema_invalido(request: Request, error: RequestValidationError):
    detalles = []
    for fallo in error.errors():
        ruta = fallo.get("loc", ())
        if ruta and ruta[0] in {"body", "query", "path", "header"}:
            ruta = ruta[1:]
        campo = ".".join(str(parte) for parte in ruta)
        valor = fallo.get("input")
        sensible = any(nombre in campo.lower() for nombre in
                       ("password", "contrasena", "token", "codigo"))
        if not ruta or sensible or fallo.get("type") == "missing" or not isinstance(valor, (str, int, float, bool)):
            valor = ""
        else:
            valor = str(valor)[:100]
        detalles.append({"campo": campo, "motivo": fallo["msg"], "valor": valor})
    return respuesta_error(request, ErrorAPI(400, "VALIDACION_ESQUEMA", "Revisa los campos enviados.", detalles))


def sesion_verificada(token: HTTPAuthorizationCredentials | None = Depends(bearer)) -> dict:
    if token is None:
        raise ErrorAPI(401, "NO_AUTENTICADO", "Inicia sesión para continuar.")
    clave = getenv("SALVABOLSA_JWT_PUBLIC_KEY")
    if not clave:
        raise ErrorAPI(500, "ERROR_INTERNO", "La verificación de sesión no está configurada.")
    try:
        claims = jwt.decode(token.credentials, clave, algorithms=["RS256"],
                            options={"require": ["sub", "rol", "sid", "exp"]})
        claims["sub"] = UUID(claims["sub"])
        claims["sid"] = UUID(claims["sid"])
        if claims["rol"] == "COMERCIANTE":
            claims["cid"] = UUID(claims["cid"])
    except jwt.ExpiredSignatureError:
        raise ErrorAPI(401, "TOKEN_EXPIRADO", "La sesión ha expirado.") from None
    except (jwt.InvalidTokenError, KeyError, ValueError, TypeError, AttributeError):
        raise ErrorAPI(401, "CREDENCIALES_INVALIDAS", "La credencial no es válida.") from None
    from .servicios import sesiones

    identidad = sesiones.tocar_sesion(claims["sid"], claims["sub"])
    if claims["rol"] != identidad["rol"] or claims.get("cid") != identidad["cid"]:
        raise ErrorAPI(401, "CREDENCIALES_INVALIDAS", "La credencial no es válida.")
    return claims


def comercio_actual(claims: dict = Depends(sesion_verificada)) -> UUID:
    if claims["rol"] != "COMERCIANTE":
        raise ErrorAPI(403, "ROL_NO_PERMITIDO", "Se requiere una cuenta de comercio.")
    return claims["cid"]


def vecino_actual(claims: dict = Depends(sesion_verificada)) -> UUID:
    if claims["rol"] != "VECINO":
        raise ErrorAPI(403, "ROL_NO_PERMITIDO", "Se requiere una cuenta de vecino.")
    return claims["sub"]


def sesion_opcional(request: Request):
    valor = request.headers.get("Authorization")
    if valor is None:
        return None
    esquema, separador, credencial = valor.partition(" ")
    if esquema.lower() != "bearer" or not separador or not credencial.strip():
        raise ErrorAPI(401, "CREDENCIALES_INVALIDAS", "La credencial no es válida.")
    return sesion_verificada(HTTPAuthorizationCredentials(scheme=esquema, credentials=credencial))
