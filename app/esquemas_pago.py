from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import AwareDatetime, StrictBool, StrictStr, field_validator

from .esquemas_publicacion import Esquema, Monto


class AceptacionesPreCompra(Esquema):
    precioTotal: StrictBool
    valorMinimo: StrictBool
    alergenos: StrictBool
    contenidoSorpresa: StrictBool
    ventanaYLimiteRetiro: StrictBool
    reglaNoRetiro7030: StrictBool
    sinCancelacionPostPago: StrictBool


class IniciarPagoRequest(Esquema):
    aceptaciones: AceptacionesPreCompra
    urlRetorno: StrictStr

    @field_validator('urlRetorno')
    @classmethod
    def uri_retorno(cls, valor):
        try:
            uri = urlsplit(valor)
            valido = (uri.scheme in {'http', 'https', 'salvabolsa'}
                      and bool(uri.netloc or uri.path)
                      and (uri.scheme == 'salvabolsa' or bool(uri.hostname))
                      and not any(c.isspace() or ord(c) < 32 for c in valor))
            uri.port
        except ValueError:
            valido = False
        if not valido:
            raise ValueError('Debe ser una URI http, https o salvabolsa')
        return valor


class SesionPago(Esquema):
    sesionPagoId: str
    pedidoId: UUID
    numeroPedido: str
    monto: Monto
    moneda: Literal['CLP']
    urlPago: str
    expiraEn: AwareDatetime
    estado: Literal['CREADA']
