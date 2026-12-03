from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .nucleo.configuracion import origenes_web
from .nucleo.errores import registrar_errores
from .rutas_rescates import router as rescates
from .rutas_vecinos import router as vecinos
from .rutas_plantillas import router as plantillas
from .rutas_publicaciones import router as publicaciones

app = FastAPI(title="Salva Bolsa API", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=origenes_web(),
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "X-Idempotency-Key"],
)
registrar_errores(app)
app.include_router(plantillas)
app.include_router(publicaciones)
app.include_router(vecinos)
app.include_router(rescates)
