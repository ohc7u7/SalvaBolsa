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
    def __init__(self, estado, codigo, mensaje, detalles=None):
        self.estado = estado
        self.codigo = codigo
        self.mensaje = mensaje
        self.detalles = detalles or []


def respuesta_error(request: Request, error: ErrorAPI):
    return JSONResponse(status_code=error.estado, content={
        "code": error.codigo, "message": error.mensaje, "details": error.detalles,
        "timestamp": datetime.now(ZoneInfo("America/Santiago")).isoformat(),
    })


def esquema_invalido(request: Request, error: RequestValidationError):
    motivos = {
        "missing": "Falta este campo.", "extra_forbidden": "Se envió un campo no admitido.",
        "string_too_long": "El texto supera el largo permitido.",
        "string_too_short": "El texto es demasiado corto.", "string_pattern_mismatch": "Revisa el formato.",
        "int_parsing": "Ingresa un entero.", "literal_error": "Elige una opción admitida.",
        "greater_than_equal": "El número es inferior al mínimo.",
        "less_than_equal": "El número supera el máximo.", "json_invalid": "El cuerpo debe ser JSON válido.",
    }
    detalles = []
    for fallo in error.errors():
        origen, *ruta = fallo["loc"]
        # Un nombre de campo desconocido también puede contener información privada.
        if fallo["type"] == "extra_forbidden":
            ruta = ruta[:-1]
        campo = ".".join(map(str, ruta)) or str(origen)
        motivo = motivos.get(fallo["type"], "Revisa el valor y el formato del campo.")
        detalles.append({"campo": campo, "motivo": motivo})
    return respuesta_error(request, ErrorAPI(400, "VALIDACION_ESQUEMA", "Revisa los campos enviados.", detalles))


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
