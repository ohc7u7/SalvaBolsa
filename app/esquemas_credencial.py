from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictBool, StrictInt

from .esquemas_carrito import ComercioResumen, ItemPedido
from .esquemas_publicacion import Esquema, VentanaRetiro


class CredencialRetiro(Esquema):
    credencialId: UUID
    pedidoId: UUID
    numeroPedido: str
    qrToken: str
    codigoRespaldo: Annotated[str, Field(pattern=r'^[0-9]{6}$')]
    emitidaEn: AwareDatetime
    expiraEn: AwareDatetime
    vigenciaSegundos: StrictInt
    comercio: ComercioResumen
    ventana: VentanaRetiro
    items: list[ItemPedido]
    venceAntesDelLimiteRetiro: StrictBool
    almacenamientoOffline: Literal[True]
