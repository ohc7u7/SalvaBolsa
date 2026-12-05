from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from .texto import nombre_con_contenido, sin_caracter_nulo


class PreferenciasVecino(BaseModel):
    anticipacionRecordatorioMin: Annotated[int, Field(strict=True, ge=0)]
    canales: Annotated[list[Literal["EMAIL", "SMS", "PUSH"]], Field(min_length=1)]

    @field_validator("canales")
    @classmethod
    def canales_unicos(cls, canales):
        if len(canales) != len(set(canales)):
            raise ValueError("Los canales deben ser distintos.")
        return canales


class CambiosPerfil(BaseModel):
    validar_texto = field_validator("nombre", "telefono", "email", "comuna", "barrio", mode="before")(sin_caracter_nulo)

    model_config = ConfigDict(extra="forbid")

    nombre: Annotated[str, Field(max_length=80)] | None = None
    telefono: Annotated[str, Field(pattern=r"^\+569[0-9]{8}$")] | None = None
    email: EmailStr | None = None
    comuna: str | None = None
    barrio: Annotated[str, Field(max_length=80)] | None = None
    preferencias: PreferenciasVecino | None = None

    validar_nombre = field_validator("nombre")(nombre_con_contenido)

    @model_validator(mode="after")
    def validar_campos_enviados(self):
        if not self.model_fields_set or any(getattr(self, campo) is None for campo in self.model_fields_set):
            raise ValueError("Envía al menos un campo con valor.")
        return self


class PerfilVecino(BaseModel):
    usuarioId: UUID
    nombre: str
    email: str
    telefono: str
    comuna: Literal["TEMUCO", "PADRE_LAS_CASAS"]
    barrio: str | None = None
    estado: Literal["ACTIVA", "PENDIENTE_VERIFICACION", "BLOQUEADA_TEMPORAL"]
    preferencias: PreferenciasVecino
    emailPendienteVerificacion: str | None = None
