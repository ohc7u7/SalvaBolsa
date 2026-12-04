from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .nucleo.configuracion import origenes_web
from .nucleo.errores import registrar_errores
from .controladores.rescates import router as rescates
from .controladores.perfil import router as vecinos
from .controladores.catalogo import router as catalogo

from .rutas_auth import router as auth
from .rutas_carrito import router as carrito
from .rutas_credenciales import router as credenciales
from .rutas_descubrir import router as descubrir
from .rutas_finanzas import router as finanzas
from .rutas_internas import router as internas
from .rutas_pagos import router as pagos
from .rutas_publicaciones import router as publicaciones
from .rutas_rescates import router as detalle_rescate
from .rutas_retiros import router as retiros
from .rutas_webhooks import router as webhooks


class Aplicacion(FastAPI):
    def build_middleware_stack(self):
        # CORS también debe envolver las respuestas del manejador de errores del servidor.
        return CORSMiddleware(
            super().build_middleware_stack(),
            allow_origins=origenes_web(),
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            expose_headers=["X-Idempotency-Replayed"],
            allow_headers=["Authorization", "Content-Type", "X-Idempotency-Key"],
        )


app = Aplicacion(title="Salva Bolsa API", version="1.0.1")
registrar_errores(app)
app.include_router(catalogo, prefix="/api/v1")
app.include_router(vecinos, prefix="/api/v1")
app.include_router(rescates, prefix="/api/v1")

app.include_router(auth, prefix="/api/v1")

app.include_router(carrito, prefix="/api/v1")

app.include_router(credenciales, prefix="/api/v1")

app.include_router(descubrir, prefix="/api/v1")

app.include_router(finanzas, prefix="/api/v1")

app.include_router(internas, prefix="/api/v1")

app.include_router(pagos, prefix="/api/v1")

app.include_router(publicaciones, prefix="/api/v1")

app.include_router(detalle_rescate, prefix="/api/v1")

app.include_router(retiros, prefix="/api/v1")

app.include_router(webhooks, prefix="/api/v1")
