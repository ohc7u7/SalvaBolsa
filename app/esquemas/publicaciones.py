from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator, model_validator

from .plantillas import Categoria

INT32_MAX = 2147483647
INT64_MAX = 9223372036854775807
Cantidad = Annotated[int, Field(strict=True, ge=1, le=INT32_MAX)]
Monto = Annotated[int, Field(strict=True, ge=1, le=INT64_MAX)]


class Esquema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PublicacionBorrador(Esquema):
    plantillaId: UUID
    cantidad: Cantidad
    valorMinimoGarantizado: Monto
    precioRemate: Monto
    ventanaInicio: AwareDatetime
    ventanaFin: AwareDatetime

    @model_validator(mode="after")
    def total_potencial_int64(self):
        if self.cantidad * self.precioRemate > INT64_MAX:
            raise ValueError("cantidad * precioRemate excede el máximo int64")
        return self

    @field_validator("ventanaInicio", "ventanaFin", mode="before")
    @classmethod
    def fecha_con_zona(cls, valor):
        if isinstance(valor, (int, float, bool)):
            raise ValueError("Se requiere una fecha ISO 8601 con zona")
        if isinstance(valor, str):
            try:
                fecha = datetime.fromisoformat(valor)
            except ValueError:
                raise ValueError("Se requiere una fecha ISO 8601 con zona") from None
            if fecha.utcoffset() is None:
                raise ValueError("Se requiere una fecha ISO 8601 con zona")
        return valor


class PublicarBolsasRequest(PublicacionBorrador):
    declaracionSanitaria: StrictBool


class PlantillaResumen(Esquema):
    plantillaId: UUID
    nombre: str
    categoria: Categoria


class VentanaRetiro(Esquema):
    inicio: AwareDatetime
    fin: AwareDatetime
    limiteRetiro: AwareDatetime
    corteCierre: AwareDatetime


class PrevisualizacionPublicacion(Esquema):
    borrador: PublicacionBorrador
    plantilla: PlantillaResumen
    descuentoPorcentaje: StrictInt
    ahorroMinimo: StrictInt
    ventana: VentanaRetiro
    totalPotencial: StrictInt
    comisionPorcentaje: StrictInt


class ConteoBolsas(Esquema):
    total: StrictInt
    disponible: StrictInt
    reservada: StrictInt
    retirada: StrictInt
    expirada: StrictInt
    despublicada: StrictInt


class PedidoResumenComercio(Esquema):
    pedidoId: UUID
    numeroPedido: str
    vecinoNombre: str
    cantidadBolsas: Annotated[int, Field(strict=True, ge=1, le=3)]
    total: StrictInt
    estado: Literal["RESERVADA", "CONFIRMADA", "RETIRADA", "EXPIRADA_NO_SHOW", "ANULADA", "CANCELADA_REEMBOLSADA"]
    ventana: VentanaRetiro


class PublicacionComercio(Esquema):
    publicacionId: UUID
    plantilla: PlantillaResumen
    precioRemate: StrictInt
    valorMinimoGarantizado: StrictInt
    descuentoPorcentaje: StrictInt
    ventana: VentanaRetiro
    conteo: ConteoBolsas
    ventaAbierta: StrictBool
    totalPotencial: StrictInt
    pedidosConfirmados: list[PedidoResumenComercio] = Field(default_factory=list)
    creadaEn: AwareDatetime


class PageMeta(Esquema):
    page: StrictInt
    size: StrictInt
    totalItems: StrictInt
    totalPages: StrictInt


class PaginaPublicacionesComercio(Esquema):
    items: list[PublicacionComercio]
    meta: PageMeta


class DespublicarRequest(Esquema):
    cantidad: Cantidad


class DespublicarResponse(Esquema):
    publicacionId: UUID
    cantidadSolicitada: StrictInt
    cantidadDespublicada: StrictInt
    conteo: ConteoBolsas


class ConsultaPublicaciones(Esquema):
    fecha: date | None = None
    page: Annotated[int, Field(ge=0, le=INT32_MAX,
                               json_schema_extra=lambda s: (s.pop("maximum", None), s.update(format="int32")))] = 0
    size: Annotated[int, Field(ge=1, le=100, json_schema_extra={"format": "int32"})] = 20

    @field_validator("page", "size", mode="before")
    @classmethod
    def entero_query(cls, valor):
        if isinstance(valor, str) and valor.isascii() and valor.isdecimal():
            return int(valor)
        if type(valor) is not int:
            raise ValueError("Debe ser un entero")
        return valor


class DatosBorrador(BaseModel):
    plantillaId: UUID
    cantidad: int
    precioRemate: int
    valorMinimoGarantizado: int
    ventanaInicio: datetime
    ventanaFin: datetime


class BorradorSimilar(BaseModel):
    publicacionOrigenId: UUID
    borrador: DatosBorrador
    horarioValido: bool
    advertencias: list[str]
