from uuid import UUID

from fastapi import APIRouter, Depends

from ..esquemas.perfil import CambiosPerfil, PerfilVecino
from ..nucleo.ruta_json import RutaJSON
from ..nucleo.sesion import vecino_actual
from ..servicios import usuarios_comercios


router = APIRouter(route_class=RutaJSON, prefix="/vecinos", tags=["Auth"])


@router.get("/me", operation_id="obtenerPerfilVecino", response_model=PerfilVecino,
            response_model_exclude_none=True)
def obtener_perfil(usuario: UUID = Depends(vecino_actual)):
    return usuarios_comercios.obtener_perfil(usuario)


@router.patch("/me", operation_id="actualizarPerfilVecino", response_model=PerfilVecino,
              response_model_exclude_none=True)
def actualizar_perfil(datos: CambiosPerfil, usuario: UUID = Depends(vecino_actual)):
    return usuarios_comercios.actualizar_perfil(datos, usuario)
