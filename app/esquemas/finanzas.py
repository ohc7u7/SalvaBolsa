from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, StrictInt

from .publicaciones import Esquema, VentanaRetiro
from .texto import sin_caracter_nulo

EstadoRetiroFondos = Literal['EN_TRANSFERENCIA', 'TRANSFERIDO', 'FALLIDO_REVERTIDO']
UMBRAL_MINIMO_CLP = 5000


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
    monto: Annotated[StrictInt, Field(ge=UMBRAL_MINIMO_CLP, json_schema_extra={'format': 'int64'})]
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


RESPUESTAS_ERROR = {codigo: {'model': ErrorResponse, 'description': descripcion} for codigo, descripcion in {
    400: 'Error de validación de esquema (tipos, formatos, campos requeridos).',
    401: 'No autenticado, token inválido o expirado, o credencial de servicio inválida.',
    403: 'Permisos insuficientes.', 404: 'Recurso no encontrado.',
    409: 'Conflicto con el estado actual del recurso.',
    422: 'La solicitud incumple una regla de negocio.', 500: 'Error interno del servidor.',
}.items()}

Entero32 = Annotated[StrictInt, Field(json_schema_extra={'format': 'int32'})]
Entero64 = Annotated[StrictInt, Field(json_schema_extra={'format': 'int64'})]
TipoMovimiento = Literal['VENTA', 'LIBERACION', 'COMPENSACION_NO_RETIRO',
                         'TRANSFERENCIA', 'REVERSA_TRANSFERENCIA']
EstadoFondos = Literal['EN_CUSTODIA', 'DISPONIBLE', 'EN_TRANSFERENCIA', 'TRANSFERIDO', 'REEMBOLSADO']


class PedidoPendienteRetiro(Esquema):
    pedidoId: UUID
    numeroPedido: str
    vecinoNombre: str
    cantidadBolsas: Entero32
    total: Annotated[Entero64, Field(ge=0)]
    ventana: VentanaRetiro


class RetirosValidados(Esquema):
    cantidad: Entero32
    montoLiberado: Entero64


class CompensacionesNoRetiro(RetirosValidados):
    montoPedidos: Entero64


class ResumenSemanal(Esquema):
    semanaInicio: AwareDatetime
    semanaFin: AwareDatetime
    ingresosBrutosLiberados: Entero64
    retirosValidados: RetirosValidados
    compensacionesNoRetiro: CompensacionesNoRetiro
    bolsasVendidas: Entero32
    bolsasRetiradas: Entero32
    bolsasNoRetiradas: Entero32
    retirosPendientesHoy: list[PedidoPendienteRetiro]


class Saldo(Esquema):
    enCustodia: Entero64
    disponible: Entero64
    enTransferencia: Entero64
    totalTransferido: Entero64
    umbralRetiro: Entero64
    retiroHabilitado: StrictBool
    cuentaAbono: CuentaAbonoEnmascarada | None = None


class Movimiento(Esquema):
    movimientoId: UUID
    fecha: AwareDatetime
    tipo: TipoMovimiento
    pedidoId: UUID | None = None
    numeroPedido: str | None = None
    retiroFondosId: UUID | None = None
    monto: Entero64
    estadoFondos: EstadoFondos


class PaginaMovimientos(Esquema):
    items: list[Movimiento]
    meta: PageMeta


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
