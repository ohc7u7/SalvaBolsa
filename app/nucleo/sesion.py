from os import getenv
from uuid import UUID

import jwt
from fastapi import Depends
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
                            options={"require": ["sub", "rol", "exp"]})
        claims["sub"] = UUID(claims["sub"])
        if claims["rol"] == "COMERCIANTE":
            claims["cid"] = UUID(claims["cid"])
        return claims
    except jwt.ExpiredSignatureError:
        raise ErrorAPI(401, "TOKEN_EXPIRADO", "La sesión ha expirado.") from None
    except (jwt.InvalidTokenError, KeyError, ValueError, TypeError, AttributeError):
        raise ErrorAPI(401, "CREDENCIALES_INVALIDAS", "La credencial no es válida.") from None


def comercio_actual(claims: dict = Depends(sesion_verificada)) -> UUID:
    if claims["rol"] != "COMERCIANTE":
        raise ErrorAPI(403, "ROL_NO_PERMITIDO", "Se requiere una cuenta de comercio.")
    return claims["cid"]


def vecino_actual(claims: dict = Depends(sesion_verificada)) -> UUID:
    if claims["rol"] != "VECINO":
        raise ErrorAPI(403, "ROL_NO_PERMITIDO", "Se requiere una cuenta de vecino.")
    return claims["sub"]
