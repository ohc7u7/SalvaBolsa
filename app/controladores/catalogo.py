from uuid import UUID

from fastapi import APIRouter, Depends

from ..esquemas.plantillas import PlantillaEntrada, PlantillaSalida
from ..esquemas.publicaciones import BorradorSimilar
from ..nucleo.ruta_json import RutaJSON
from ..nucleo.sesion import comercio_actual
from ..servicios import bolsas_catalogo


router = APIRouter(route_class=RutaJSON, tags=["Bolsas"])


@router.post("/comercios/me/plantillas", response_model=PlantillaSalida, status_code=201, operation_id="crearPlantilla")
def crear(datos: PlantillaEntrada, comercio: UUID = Depends(comercio_actual)):
    return bolsas_catalogo.crear(datos, comercio)


@router.get("/comercios/me/plantillas/{plantillaId}", response_model=PlantillaSalida, operation_id="obtenerPlantilla")
def obtener(plantillaId: UUID, comercio: UUID = Depends(comercio_actual)):
    return bolsas_catalogo.obtener(plantillaId, comercio)


@router.get("/comercios/me/plantillas", response_model=list[PlantillaSalida], operation_id="listarPlantillas")
def listar(incluirArchivadas: bool = False, comercio: UUID = Depends(comercio_actual)):
    return bolsas_catalogo.listar(incluirArchivadas, comercio)


@router.put("/comercios/me/plantillas/{plantillaId}", response_model=PlantillaSalida, operation_id="editarPlantilla")
def editar(plantillaId: UUID, datos: PlantillaEntrada, comercio: UUID = Depends(comercio_actual)):
    return bolsas_catalogo.editar(plantillaId, datos, comercio)


@router.post("/comercios/me/plantillas/{plantillaId}/archivar", response_model=PlantillaSalida, operation_id="archivarPlantilla")
def archivar(plantillaId: UUID, comercio: UUID = Depends(comercio_actual)):
    return bolsas_catalogo.archivar(plantillaId, comercio)


@router.get("/comercios/me/publicaciones/{publicacionId}/similar",
            operation_id="obtenerBorradorSimilar", response_model=BorradorSimilar)
def obtener_borrador_similar(publicacionId: UUID, comercio: UUID = Depends(comercio_actual)):
    return bolsas_catalogo.obtener_borrador_similar(publicacionId, comercio)
