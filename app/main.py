import os

import psycopg

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from fastapi.exceptions import RequestValidationError
from .rutas_descubrir import router as descubrir
from .rutas_rescates import router as rescates
from .rutas_auth import router as auth
from .rutas_vecinos import router as vecinos
from .rutas_plantillas import router as plantillas
from .rutas_publicaciones import router as publicaciones
from .rutas_carrito import router as carrito
from .rutas_pagos import router as pagos
from .rutas_credenciales import router as credenciales
from .rutas_retiros import router as retiros
from .rutas_finanzas import router as finanzas
from .rutas_webhooks import router as webhooks
from .rutas_internas import router as internas
from .sesion import ErrorAPI, respuesta_error, esquema_invalido

app = FastAPI(title="Salva Bolsa API", version="1.0.1")

origins = os.getenv("SALVABOLSA_WEB_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in origins.split(",") if origin.strip()],
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "X-Idempotency-Key"],
    expose_headers=["X-Idempotency-Replayed"],
)

@app.exception_handler(psycopg.OperationalError)
def error_conexion(request: Request, exc: psycopg.OperationalError):
    return respuesta_error(request, ErrorAPI(500, "ERROR_INTERNO", "No se pudo completar la solicitud."))


app.add_exception_handler(ErrorAPI, respuesta_error)


@app.exception_handler(RequestValidationError)
def error_esquema(request: Request, exc: RequestValidationError):
    # Una URI de retorno puede contener credenciales; no reflejarla en errores.
    errores = [dict(e, input=None) if ('urlRetorno' in e.get('loc', ())
               or request.url.path.startswith('/api/v1/comercios/me/validaciones-retiro')) else e
               for e in exc.errors()]
    return esquema_invalido(request, RequestValidationError(errores))


app.include_router(plantillas, prefix="/api/v1")
app.include_router(publicaciones, prefix="/api/v1")
app.include_router(carrito, prefix="/api/v1")
app.include_router(pagos, prefix="/api/v1")
app.include_router(credenciales, prefix="/api/v1")
app.include_router(retiros, prefix="/api/v1")
app.include_router(finanzas, prefix="/api/v1")
app.include_router(webhooks, prefix="/api/v1")
app.include_router(internas, prefix="/api/v1")
app.include_router(vecinos, prefix="/api/v1")
app.include_router(rescates, prefix="/api/v1")
app.include_router(auth, prefix="/api/v1")
app.include_router(descubrir, prefix="/api/v1")
