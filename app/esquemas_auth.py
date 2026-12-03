from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(repr=False)

    @field_validator("email")
    @classmethod
    def correo_minusculas(cls, valor):
        return valor.lower()


class RefreshRequest(BaseModel):
    refreshToken: str = Field(min_length=1, repr=False)


class TokenResponse(BaseModel):
    accessToken: str
    tokenType: Literal["Bearer"]
    expiresIn: int
    refreshToken: str
    rol: Literal["VECINO", "COMERCIANTE"]
    usuarioId: UUID
    comercioId: UUID | None = None


class EmailRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    email: EmailStr

    @field_validator("email")
    @classmethod
    def correo_minusculas(cls, valor):
        return valor.lower()


class RegistroVecinoRequest(EmailRequest):
    nombre: str = Field(min_length=2, max_length=80)
    telefono: str = Field(pattern=r"^\+569[0-9]{8}$")
    password: str = Field(repr=False)
    comuna: str
    barrio: str = Field(default="", max_length=80)
    aceptaTerminos: bool


class TokenEnlaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    token: str = Field(min_length=16, repr=False)


class CuentaRegistrada(BaseModel):
    usuarioId: UUID
    email: EmailStr
    rol: Literal["VECINO", "COMERCIANTE"]
    estado: Literal["PENDIENTE_VERIFICACION", "ACTIVA", "BLOQUEADA_TEMPORAL"]
    creadoEn: datetime


class MensajeGenerico(BaseModel):
    mensaje: str
