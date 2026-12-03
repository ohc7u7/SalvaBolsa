from typing import Annotated, Literal

from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, field_validator

from .texto import sin_caracter_nulo

Categoria = Literal["LACTEOS", "PANADERIA_PASTELERIA", "ABARROTES", "FIAMBRERIA", "FRUTAS_VERDURAS"]
Alergeno = Literal[
    "GLUTEN", "LECHE_LACTOSA", "HUEVO", "FRUTOS_SECOS", "MANI", "SOYA",
    "PESCADO", "CRUSTACEOS_MARISCOS", "SESAMO", "SULFITOS", "SIN_ALERGENOS_DECLARADOS",
]


class DatosPlantilla(BaseModel):
    nombre: Annotated[str, Field(min_length=1, max_length=60)]
    categoria: Categoria
    descripcionContenido: Annotated[str, Field(min_length=1, max_length=200)]
    alergenos: Annotated[list[Alergeno], Field(min_length=1)]
    valorReferencia: Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]

    @field_validator("alergenos")
    @classmethod
    def verificar_declaracion(cls, valores: list[Alergeno]) -> list[Alergeno]:
        if len(set(valores)) != len(valores):
            raise ValueError("Los alérgenos deben ser únicos")
        if "SIN_ALERGENOS_DECLARADOS" in valores and len(valores) > 1:
            raise ValueError("La declaración sin alérgenos debe ir sola")
        return valores


class PlantillaEntrada(DatosPlantilla):
    validar_texto = field_validator("nombre", "descripcionContenido", mode="before")(sin_caracter_nulo)

    @field_validator("nombre", "descripcionContenido")
    @classmethod
    def texto_con_contenido(cls, texto):
        if not texto.strip():
            raise ValueError("Escribe al menos un carácter distinto de espacio.")
        return texto


class PlantillaSalida(DatosPlantilla):
    plantillaId: UUID
    archivada: bool
    creadaEn: AwareDatetime
    actualizadaEn: AwareDatetime
