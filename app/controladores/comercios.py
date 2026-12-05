from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends
from psycopg.rows import dict_row

from ..esquemas.comercios import ActualizarPerfilLocalRequest, PerfilLocal
from ..esquemas.finanzas import CuentaAbonoEnmascarada, CuentaAbonoRequest, ErrorResponse, RESPUESTAS_ERROR
from ..nucleo.conexion import conexion, lectura_consistente
from ..nucleo.ruta_json import RutaJSON
from ..nucleo.sesion import comercio_actual
from ..servicios import cuentas_abono, perfil_comercio

router = APIRouter(prefix='/comercios/me', tags=['Comercios'], route_class=RutaJSON)


@router.get('', operation_id='obtenerPerfilLocal', response_model=PerfilLocal,
            responses=RESPUESTAS_ERROR, response_model_exclude_none=True)
def obtener_perfil(comercio: UUID = Depends(comercio_actual)):
    with lectura_consistente() as conn:
        return perfil_comercio.obtener(conn, comercio)


@router.patch('', operation_id='actualizarPerfilLocal', response_model=PerfilLocal,
              responses=RESPUESTAS_ERROR, response_model_exclude_none=True)
def actualizar_perfil(datos: ActualizarPerfilLocalRequest, comercio: UUID = Depends(comercio_actual)):
    with conexion() as conn:
        return perfil_comercio.actualizar(conn, comercio, datos)


@router.put('/cuenta-abono', operation_id='registrarCuentaAbono', response_model=CuentaAbonoEnmascarada,
            responses={409: {'model': ErrorResponse,
                             'description': 'Cambio restringido por retiro de fondos en curso o pedidos pendientes.'},
                       422: {'model': ErrorResponse, 'description': 'RUT del titular inválido.'}})
def registrar_cuenta_abono(datos: CuentaAbonoRequest, comercio: UUID = Depends(comercio_actual)):
    with psycopg.connect(row_factory=dict_row) as conn:
        return cuentas_abono.registrar(conn, comercio, datos)
