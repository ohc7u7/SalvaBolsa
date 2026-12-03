from datetime import datetime
from uuid import UUID

from pydantic import BaseModel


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
