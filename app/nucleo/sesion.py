from os import getenv
from uuid import UUID

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .errores import ErrorAPI


bearer = HTTPBearer(auto_error=False)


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
    from ..servicios import sesiones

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
