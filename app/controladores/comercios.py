from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends
from psycopg.rows import dict_row

from ..esquemas.finanzas import CuentaAbonoEnmascarada, CuentaAbonoRequest, ErrorResponse
from ..nucleo.sesion import comercio_actual
from ..servicios import cuentas_abono

router = APIRouter(prefix='/comercios/me', tags=['Comercios'])


@router.put('/cuenta-abono', operation_id='registrarCuentaAbono', response_model=CuentaAbonoEnmascarada,
            responses={409: {'model': ErrorResponse,
                             'description': 'Cambio restringido por retiro de fondos en curso o pedidos pendientes.'},
                       422: {'model': ErrorResponse, 'description': 'RUT del titular inválido.'}})
def registrar_cuenta_abono(datos: CuentaAbonoRequest, comercio: UUID = Depends(comercio_actual)):
    with psycopg.connect(row_factory=dict_row) as conn:
        return cuentas_abono.registrar(conn, comercio, datos)
