import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI(title="Salva Bolsa API", version="1.0.0")

# Para otros entornos, indicar los origenes del cliente web separados por coma.
origins = os.getenv("SALVABOLSA_WEB_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in origins.split(",") if origin.strip()],
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "X-Idempotency-Key"],
)

from fastapi.exceptions import RequestValidationError
from .rutas_plantillas import router
from .sesion import ErrorAPI, respuesta_error, esquema_invalido

app.add_exception_handler(ErrorAPI, respuesta_error)
app.add_exception_handler(RequestValidationError, esquema_invalido)
app.include_router(router)
