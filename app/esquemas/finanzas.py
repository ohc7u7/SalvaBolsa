from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, StrictInt

from .publicaciones import Esquema
from .texto import sin_caracter_nulo

EstadoRetiroFondos = Literal['EN_TRANSFERENCIA', 'TRANSFERIDO', 'FALLIDO_REVERTIDO']


class SolicitudRetiroFondosRequest(Esquema):
    confirmado: StrictBool


TipoCuentaBancaria = Literal['CORRIENTE', 'VISTA', 'AHORRO', 'CUENTA_RUT']
TextoCuenta = Annotated[str, Field(strict=True, min_length=1, max_length=100, pattern=r'\S'),
                        AfterValidator(sin_caracter_nulo)]


class CuentaAbonoRequest(Esquema):
    titular: TextoCuenta
    rutTitular: Annotated[str, Field(strict=True, pattern=r'^\d{7,8}-[\dkK]$')]
    banco: TextoCuenta
    tipoCuenta: TipoCuentaBancaria
    numeroCuenta: Annotated[str, Field(strict=True, pattern=r'^\d{6,20}$')]


class CuentaAbonoEnmascarada(Esquema):
    titular: str
    banco: str
    tipoCuenta: TipoCuentaBancaria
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


class WebhookEventoTransferencia(BaseModel):
    model_config = ConfigDict(extra='ignore', strict=True)
    eventId: Annotated[str, Field(min_length=1, max_length=150), AfterValidator(sin_caracter_nulo)]
    tipo: Literal['TRANSFERENCIA_COMPLETADA', 'TRANSFERENCIA_FALLIDA']
    ocurridoEn: AwareDatetime
    transferenciaId: Annotated[str, Field(min_length=1, max_length=150), AfterValidator(sin_caracter_nulo)]
    referencia: UUID
    monto: StrictInt = Field(ge=1)
    moneda: Literal['CLP']
    motivoFallo: Annotated[str | None, AfterValidator(sin_caracter_nulo)] = None


class WebhookTransferenciaAck(BaseModel):
    eventId: str
    resultado: Literal['PROCESADO', 'DUPLICADO_IGNORADO']
    estadoRetiro: EstadoRetiroFondos
    procesadoEn: AwareDatetime
