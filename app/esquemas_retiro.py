from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictInt

from .esquemas_carrito import ItemPedido
from .esquemas_publicacion import Esquema, Monto, VentanaRetiro


class ValidacionPorQR(Esquema):
    metodo: Literal['QR']
    qrToken: str


class ValidacionPorCodigo(Esquema):
    metodo: Literal['CODIGO_RESPALDO']
    codigoRespaldo: Annotated[str, Field(pattern=r'^[0-9]{6}$')]


SolicitudValidacionRetiro = Annotated[
    ValidacionPorQR | ValidacionPorCodigo, Field(discriminator='metodo')]


class PedidoVerificado(Esquema):
    pedidoId: UUID
    numeroPedido: str
    vecinoNombre: str
    items: list[ItemPedido]
    total: Monto
    ventana: VentanaRetiro


class VerificacionRetiro(Esquema):
    validacionId: UUID
    metodo: Literal['QR', 'CODIGO_RESPALDO']
    expiraEn: AwareDatetime
    pedido: PedidoVerificado


class EntregaConfirmada(Esquema):
    pedidoId: UUID
    numeroPedido: str
    estado: Literal['RETIRADA']
    retiradoEn: AwareDatetime
    montoLiberado: Monto
    porcentajeLiberado: Literal[100]
    estadoFondos: Literal['DISPONIBLE']
    saldoDisponible: StrictInt
    credencialInvalidada: Literal[True]
