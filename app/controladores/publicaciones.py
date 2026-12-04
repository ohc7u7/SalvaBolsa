from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends
from psycopg.rows import dict_row

from ..nucleo.sesion import comercio_actual
from typing import Annotated
from fastapi import Query
from ..esquemas.publicaciones import (
    ConsultaPublicaciones, DespublicarRequest, DespublicarResponse,
    PaginaPublicacionesComercio, PrevisualizacionPublicacion, PublicacionBorrador,
    PublicacionComercio, PublicarBolsasRequest,
)
from ..servicios import idempotencia, publicaciones

router = APIRouter(tags=["Bolsas"])
@router.post("/comercios/me/publicaciones/previsualizacion", response_model=PrevisualizacionPublicacion,
             operation_id="previsualizarPublicacion")
def previsualizar_publicacion(datos: PublicacionBorrador, comercio: UUID = Depends(comercio_actual)):
    with psycopg.connect(row_factory=dict_row) as conn:
        return publicaciones.previsualizar(conn, comercio, datos)


@router.get("/comercios/me/publicaciones", response_model=PaginaPublicacionesComercio,
            operation_id="listarPublicacionesComercio")
def listar_publicaciones(consulta: Annotated[ConsultaPublicaciones, Query()],
                        comercio: UUID = Depends(comercio_actual)):
    with psycopg.connect(row_factory=dict_row) as conn:
        return publicaciones.listar(conn, comercio, consulta)


@router.post("/comercios/me/publicaciones", response_model=PublicacionComercio, status_code=201,
             operation_id="publicarBolsas")
def publicar_bolsas(datos: PublicarBolsasRequest, comercio: UUID = Depends(comercio_actual),
                   clave: UUID | None = Depends(idempotencia.clave_opcional)):
    with psycopg.connect(row_factory=dict_row) as conn:
        resultado = publicaciones.publicar(conn, comercio, datos, clave)
    return idempotencia.a_json(resultado)


@router.get("/comercios/me/publicaciones/{publicacionId}", response_model=PublicacionComercio,
            operation_id="obtenerPublicacionComercio")
def obtener_publicacion_comercio(publicacionId: UUID, comercio: UUID = Depends(comercio_actual)):
    with psycopg.connect(row_factory=dict_row) as conn:
        return publicaciones.obtener(conn, comercio, publicacionId)


@router.post("/comercios/me/publicaciones/{publicacionId}/despublicar", response_model=DespublicarResponse,
             operation_id="despublicarBolsas")
def despublicar_bolsas(publicacionId: UUID, datos: DespublicarRequest,
                      comercio: UUID = Depends(comercio_actual)):
    with psycopg.connect(row_factory=dict_row) as conn:
        return publicaciones.despublicar(conn, comercio, publicacionId, datos.cantidad)
