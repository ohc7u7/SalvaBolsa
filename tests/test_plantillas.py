import pytest
from pydantic import ValidationError

from app.plantillas import PlantillaEntrada


def datos():
    return dict(nombre="Pan del día", categoria="PANADERIA_PASTELERIA",
                descripcionContenido="Puede incluir hallullas", alergenos=["GLUTEN"],
                valorReferencia=9500)


@pytest.mark.parametrize("campo,valor", [
    ("nombre", ""), ("nombre", "a" * 61), ("descripcionContenido", "a" * 201),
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
