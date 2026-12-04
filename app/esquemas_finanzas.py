from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictBool, StrictInt

from .esquemas_publicacion import Esquema

EstadoRetiroFondos = Literal['EN_TRANSFERENCIA', 'TRANSFERIDO', 'FALLIDO_REVERTIDO']


class SolicitudRetiroFondosRequest(Esquema):
    confirmado: StrictBool


class CuentaAbonoEnmascarada(Esquema):
    titular: str
    banco: str
    tipoCuenta: Literal['CORRIENTE', 'VISTA', 'AHORRO', 'CUENTA_RUT']
    numeroEnmascarado: str


class IntentoTransferencia(Esquema):
    intento: Annotated[StrictInt, Field(json_schema_extra={'format': 'int32'})]
    ejecutadoEn: AwareDatetime
    resultado: Literal['ACEPTADA', 'RECHAZADA', 'SIN_RESPUESTA']


class RetiroFondos(Esquema):
    retiroFondosId: UUID
    monto: Annotated[StrictInt, Field(ge=5000, json_schema_extra={'format': 'int64'})]
    estado: EstadoRetiroFondos
    cuentaDestino: CuentaAbonoEnmascarada
    solicitadoEn: AwareDatetime
    transferidoEn: AwareDatetime | None = None
    transferenciaId: str | None = None
    intentos: list[IntentoTransferencia]


class PageMeta(Esquema):
    page: Annotated[StrictInt, Field(json_schema_extra={'format': 'int32'})]
    size: Annotated[StrictInt, Field(json_schema_extra={'format': 'int32'})]
    totalItems: Annotated[StrictInt, Field(json_schema_extra={'format': 'int64'})]
    totalPages: Annotated[StrictInt, Field(json_schema_extra={'format': 'int32'})]


class PaginaRetirosFondos(Esquema):
    items: list[RetiroFondos]
    meta: PageMeta


class ErrorDetail(Esquema):
    campo: str
    motivo: str
    valor: str | None = None


class ErrorResponse(Esquema):
    code: str
    message: str
    details: list[ErrorDetail]
    timestamp: AwareDatetime
    traceId: str | None = None
