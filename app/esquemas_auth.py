from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


from .esquemas.texto import nombre_con_contenido, sin_caracter_nulo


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
    validar_texto = field_validator("nombre", "barrio", mode="before")(sin_caracter_nulo)
    validar_nombre = field_validator("nombre")(nombre_con_contenido)

    nombre: str = Field(min_length=2, max_length=80)
    telefono: str = Field(pattern=r"^\+569[0-9]{8}$")
    password: str = Field(repr=False)
    comuna: str
    barrio: str = Field(default="", max_length=80)
    aceptaTerminos: bool


class TokenEnlaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    token: str = Field(min_length=16, repr=False)


class RestablecerPasswordRequest(TokenEnlaceRequest):
    nuevaPassword: str = Field(repr=False)


class CuentaRegistrada(BaseModel):
    usuarioId: UUID
    email: EmailStr
    rol: Literal["VECINO", "COMERCIANTE"]
    estado: Literal["PENDIENTE_VERIFICACION", "ACTIVA", "BLOQUEADA_TEMPORAL"]
    creadoEn: datetime


class MensajeGenerico(BaseModel):
    mensaje: str


class ResponsableComercio(EmailRequest):
    nombre: str = Field(max_length=80)
    telefono: str = Field(pattern=r"^\+569[0-9]{8}$")
    password: str = Field(repr=False)


class CredencialHabilitante(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tipo: Literal["PATENTE_COMERCIAL"]
    numero: str = Field(repr=False)


class HorarioHabitualRegistro(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    inicio: str = Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    fin: str = Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")


class LocalRegistro(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    nombreComercial: str = Field(max_length=80)
    direccion: str = Field(max_length=160)
    comuna: str
    telefonoContacto: str = Field(pattern=r"^\+569[0-9]{8}$")
    horaCierre: str = Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    horarioHabitualRetiro: HorarioHabitualRegistro


class RegistroComercioRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    responsable: ResponsableComercio
    rutComercial: str = Field(pattern=r"^[0-9]{7,8}-[0-9kK]$")
    credencialHabilitante: CredencialHabilitante
    local: LocalRegistro
    aceptaTerminos: bool


class UbicacionRegistrada(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class ComercioRegistrado(BaseModel):
    model_config = ConfigDict(extra="forbid")
    usuarioId: UUID
    comercioId: UUID
    rol: Literal["COMERCIANTE"]
    estado: Literal["ACTIVA"]
    nombreComercial: str
    comuna: Literal["TEMUCO", "PADRE_LAS_CASAS"]
    ubicacion: UbicacionRegistrada
    creadoEn: datetime
