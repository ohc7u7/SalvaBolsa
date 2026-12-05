from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, Field, model_validator

from .auth import HorarioHabitualRegistro, UbicacionRegistrada
from .finanzas import CuentaAbonoEnmascarada
from .publicaciones import Esquema
from .texto import sin_caracter_nulo


Comuna = Literal["TEMUCO", "PADRE_LAS_CASAS"]
HoraLocal = Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
NombreComercial = Annotated[str, Field(max_length=80, pattern=r"\S"), AfterValidator(sin_caracter_nulo)]
Direccion = Annotated[str, Field(max_length=160, pattern=r"\S"), AfterValidator(sin_caracter_nulo)]
Telefono = Annotated[str, Field(pattern=r"^\+569[0-9]{8}$")]


class ActualizarPerfilLocalRequest(Esquema):
    nombreComercial: NombreComercial | None = None
    direccion: Direccion | None = None
    comuna: Comuna | None = None
    telefonoContacto: Telefono | None = None
    horaCierre: HoraLocal | None = None
    horarioHabitualRetiro: HorarioHabitualRegistro | None = None

    @model_validator(mode="after")
    def validar_cambios(self):
        if not self.model_fields_set or any(getattr(self, campo) is None for campo in self.model_fields_set):
            raise ValueError("Envía al menos un campo con valor.")
        return self


class PerfilLocal(Esquema):
    comercioId: UUID
    rutComercial: str
    nombreComercial: str
    direccion: str
    comuna: Comuna
    ubicacion: UbicacionRegistrada
    telefonoContacto: str
    horaCierre: HoraLocal
    horarioHabitualRetiro: HorarioHabitualRegistro
    cuentaAbono: CuentaAbonoEnmascarada | None = None
    estado: Literal["PENDIENTE_VERIFICACION", "ACTIVA", "BLOQUEADA_TEMPORAL"]
