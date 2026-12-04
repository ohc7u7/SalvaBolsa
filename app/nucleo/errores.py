from datetime import datetime
from zoneinfo import ZoneInfo

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException


class ErrorAPI(Exception):
    def __init__(self, estado, codigo, mensaje, detalles=None, encabezados=None):
        self.encabezados = encabezados
        self.estado = estado
        self.codigo = codigo
        self.mensaje = mensaje
        self.detalles = detalles or []


def respuesta_error(request: Request, error: ErrorAPI):
    return JSONResponse(status_code=error.estado, headers=error.encabezados, content={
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


def ruta_desconocida(request: Request, exc: HTTPException):
    return respuesta_error(request, ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró la ruta."))


def metodo_incorrecto(request: Request, exc: HTTPException):
    respuesta = respuesta_error(request, ErrorAPI(405, "METODO_NO_PERMITIDO", "El método no está permitido."))
    respuesta.headers.update(exc.headers or {})
    ruta = request.scope.get("route")
    if ruta is not None:
        rutas = request.app.openapi()["paths"]
        operaciones = rutas.get(ruta.path_format)
        if operaciones is None:
            operaciones = rutas.get("/api/v1" + ruta.path_format, {})
        metodos = set(respuesta.headers.get("allow", "").split(", ")) - {""}
        metodos.update(m.upper() for m in operaciones if m in {"get", "head", "post", "put", "patch", "delete", "options", "trace"})
        if metodos:
            respuesta.headers["Allow"] = ", ".join(sorted(metodos))
    return respuesta


def error_interno(request: Request, exc: Exception):
    return respuesta_error(request, ErrorAPI(500, "ERROR_INTERNO", "No se pudo completar la solicitud."))


def registrar_errores(app: FastAPI):
    app.add_exception_handler(404, ruta_desconocida)
    app.add_exception_handler(405, metodo_incorrecto)
    app.add_exception_handler(Exception, error_interno)
    app.add_exception_handler(psycopg.OperationalError, error_interno)
    app.add_exception_handler(ErrorAPI, respuesta_error)
    app.add_exception_handler(RequestValidationError, esquema_invalido)
