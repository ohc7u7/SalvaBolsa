from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .nucleo.configuracion import origenes_web
from .nucleo.errores import registrar_errores
from .controladores.rescates import router as rescates
from .controladores.perfil import router as vecinos
from .controladores.catalogo import router as catalogo

app = FastAPI(title="Salva Bolsa API", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=origenes_web(),
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "X-Idempotency-Key"],
)
registrar_errores(app)
app.include_router(catalogo)
app.include_router(vecinos)
app.include_router(rescates)
