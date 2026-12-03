import pytest
from pydantic import ValidationError

from app.esquemas.plantillas import PlantillaEntrada


def datos():
    return dict(nombre="Pan del día", categoria="PANADERIA_PASTELERIA",
                descripcionContenido="Puede incluir hallullas", alergenos=["GLUTEN"],
                valorReferencia=9500)


@pytest.mark.parametrize("campo,valor", [
    ("nombre", ""), ("nombre", "   "), ("descripcionContenido", "   "), ("nombre", "a" * 61), ("descripcionContenido", "a" * 201),
    ("categoria", "OTRA"), ("alergenos", []), ("alergenos", ["GLUTEN", "GLUTEN"]),
    ("alergenos", ["SIN_ALERGENOS_DECLARADOS", "LECHE_LACTOSA"]),
    ("valorReferencia", 0), ("valorReferencia", True), ("valorReferencia", 2**63),
])
def test_rechaza_datos_invalidos(campo, valor):
    with pytest.raises(ValidationError):
        PlantillaEntrada.model_validate(datos() | {campo: valor})


def test_admite_limites_y_declaracion_sin_alergenos():
    entrada = datos() | dict(nombre="a" * 60, descripcionContenido="b" * 200,
                             alergenos=["SIN_ALERGENOS_DECLARADOS"], valorReferencia=1)
    assert PlantillaEntrada.model_validate(entrada).model_dump() == entrada


def test_salida_conserva_identidad_y_fechas_con_zona():
    from app.esquemas.plantillas import PlantillaSalida

    entrada = datos() | dict(plantillaId="2a7c9e10-3b4d-4e5f-8a6b-7c8d9e0f1a2b",
                             archivada=False, creadaEn="2026-12-02T17:00:00-03:00",
                             actualizadaEn="2026-12-02T17:00:00-03:00")
    assert PlantillaSalida.model_validate(entrada).model_dump(mode="json") == entrada
    for invalido in [dict(plantillaId="abc"), dict(creadaEn="2026-12-02T17:00:00")]:
        with pytest.raises(ValidationError):
            PlantillaSalida.model_validate(entrada | invalido)
