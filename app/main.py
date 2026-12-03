import os

import psycopg

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from starlette.exceptions import HTTPException
from fastapi.exceptions import RequestValidationError
from .rutas_rescates import router as rescates
from .rutas_vecinos import router as vecinos
from .rutas_plantillas import router as plantillas
from .rutas_publicaciones import router as publicaciones
from .sesion import ErrorAPI, respuesta_error, esquema_invalido

app = FastAPI(title="Salva Bolsa API", version="1.0.0")

origins = os.getenv("SALVABOLSA_WEB_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in origins.split(",") if origin.strip()],
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "X-Idempotency-Key"],
)

@app.exception_handler(404)
def ruta_desconocida(request: Request, exc: HTTPException):
    return respuesta_error(request, ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró la ruta."))


@app.exception_handler(405)
def metodo_incorrecto(request: Request, exc: HTTPException):
    respuesta = respuesta_error(request, ErrorAPI(405, "METODO_NO_PERMITIDO", "El método no está permitido."))
    respuesta.headers.update(exc.headers or {})
    return respuesta


@app.exception_handler(Exception)
@app.exception_handler(psycopg.OperationalError)
def error_interno(request: Request, exc: Exception):
    return respuesta_error(request, ErrorAPI(500, "ERROR_INTERNO", "No se pudo completar la solicitud."))


app.add_exception_handler(ErrorAPI, respuesta_error)
app.add_exception_handler(RequestValidationError, esquema_invalido)
app.include_router(plantillas)
app.include_router(publicaciones)
app.include_router(vecinos)
app.include_router(rescates)
