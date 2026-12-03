from typing import Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator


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
