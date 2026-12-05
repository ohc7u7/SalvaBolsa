from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .nucleo.configuracion import origenes_web
from .nucleo.errores import registrar_errores
from .controladores.rescates import router as rescates
from .controladores.perfil import router as vecinos
from .controladores.catalogo import router as catalogo

from .controladores.auth import router as auth
from .controladores.carrito import router as carrito
from .controladores.comercios import router as comercios
from .controladores.credenciales import router as credenciales
from .controladores.descubrir import router as descubrir
from .controladores.finanzas import router as finanzas
from .controladores.internas import router as internas
from .controladores.pagos import router as pagos
from .controladores.publicaciones import router as publicaciones
from .controladores.retiros import router as retiros
from .controladores.webhooks import router as webhooks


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

app.include_router(comercios, prefix="/api/v1")

app.include_router(credenciales, prefix="/api/v1")

app.include_router(descubrir, prefix="/api/v1")

app.include_router(finanzas, prefix="/api/v1")

app.include_router(internas, prefix="/api/v1")

app.include_router(pagos, prefix="/api/v1")

app.include_router(publicaciones, prefix="/api/v1")

app.include_router(retiros, prefix="/api/v1")

app.include_router(webhooks, prefix="/api/v1")
