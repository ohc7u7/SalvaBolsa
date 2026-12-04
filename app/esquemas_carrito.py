from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictBool, StrictInt

from .esquemas_publicacion import Esquema, VentanaRetiro
from .esquemas.plantillas import Categoria

Monto = Annotated[int, Field(strict=True, ge=0, le=9223372036854775807)]
EstadoPedido = Literal['RESERVADA', 'CONFIRMADA', 'RETIRADA', 'EXPIRADA_NO_SHOW', 'ANULADA', 'CANCELADA_REEMBOLSADA']
EstadoReembolso = Literal['SOLICITADO', 'REINTENTANDO', 'COMPLETADO', 'FALLIDO']


class AgregarItemCarritoRequest(Esquema):
    publicacionId: UUID
    cantidad: Annotated[int, Field(strict=True, ge=1, le=3)] = 1


class Coordenadas(Esquema):
    lat: Annotated[float, Field(ge=-90, le=90)]
    lng: Annotated[float, Field(ge=-180, le=180)]


class ComercioResumen(Esquema):
    comercioId: UUID
    nombreComercial: str
    direccion: str
    comuna: Literal['TEMUCO', 'PADRE_LAS_CASAS']
    ubicacion: Coordenadas | None = None


class ItemPedido(Esquema):
    itemId: UUID
    bolsaId: UUID
    publicacionId: UUID
    categoria: Categoria
    nombre: str
    precioRemate: Monto
    valorMinimoGarantizado: StrictInt
    estadoBolsa: Literal['DISPONIBLE', 'RESERVADA', 'RETIRADA', 'EXPIRADA', 'DESPUBLICADA']
    retencionExpiraEn: AwareDatetime | None = None


class InfoPago(Esquema):
    estado: Literal['PENDIENTE', 'APROBADO', 'RECHAZADO', 'VENCIDO']
    pagoTardio: StrictBool
    sesionPagoId: str | None = None
    transaccionId: str | None = None
    pagadoEn: AwareDatetime | None = None


class Reembolso(Esquema):
    reembolsoId: str
    motivo: Literal['PAGO_TARDIO_100', 'NO_RETIRO_30', 'COBRO_DUPLICADO_100']
    monto: Monto
    estado: EstadoReembolso
    medio: Literal['MEDIO_PAGO_ORIGINAL']
    solicitadoEn: AwareDatetime
    intentos: Annotated[int, Field(strict=True, ge=0)]
    completadoEn: AwareDatetime | None = None


class LiquidacionNoRetiro(Esquema):
    pedidoId: UUID
    numeroPedido: str
    montoTotal: StrictInt
    porcentajeComercio: StrictInt
    porcentajeReembolso: StrictInt
    compensacionComercio: StrictInt
    reembolsoVecino: StrictInt
    corteCierre: AwareDatetime
    liquidadoEn: AwareDatetime
    estadoReembolso: EstadoReembolso | None = None


class Pedido(Esquema):
    pedidoId: UUID
    numeroPedido: str
    estado: EstadoPedido
    insignia: str
    comercio: ComercioResumen
    items: Annotated[list[ItemPedido], Field(max_length=3)]
    total: Monto
    ventana: VentanaRetiro
    credencialDisponible: StrictBool
    reembolsos: list[Reembolso]
    creadoEn: AwareDatetime
    actualizadoEn: AwareDatetime
    retencionExpiraEn: AwareDatetime | None = None
    pago: InfoPago | None = None
    estadoFondos: Literal['EN_CUSTODIA', 'DISPONIBLE', 'EN_TRANSFERENCIA', 'TRANSFERIDO', 'REEMBOLSADO'] | None = None
    retiradoEn: AwareDatetime | None = None
    liquidacion: LiquidacionNoRetiro | None = None


class Carrito(Esquema):
    pedidos: list[Pedido]
    bolsasRetenidas: Annotated[int, Field(strict=True, ge=0, le=3)]
    maxBolsasRetenidas: StrictInt
    total: Monto
    horaServidor: AwareDatetime
    proximoVencimiento: AwareDatetime | None = None
