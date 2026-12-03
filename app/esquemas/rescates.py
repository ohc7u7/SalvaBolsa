from typing import Literal

from pydantic import BaseModel


class MetricasVecino(BaseModel):
    bolsasRescatadas: int
    ahorroAcumulado: int


Estado = Literal["RESERVADA", "CONFIRMADA", "RETIRADA", "EXPIRADA_NO_SHOW", "ANULADA", "CANCELADA_REEMBOLSADA"]
