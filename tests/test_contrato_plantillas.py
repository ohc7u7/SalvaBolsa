import json
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def contrato():
    ruta = Path(__file__).resolve().parents[1] / "contracts/salvabolsa.openapi.json"
    if not ruta.is_file():
        pytest.skip("Se necesita la exportación local de Apidog")
    return json.loads(ruta.read_text(encoding="utf-8-sig"))


BASE = "/comercios/me/plantillas"


@pytest.mark.parametrize("ruta, metodo, operacion, exito", [
    (BASE, "get", "listarPlantillas", "200"),
    (BASE, "post", "crearPlantilla", "201"),
    (BASE + "/{plantillaId}", "get", "obtenerPlantilla", "200"),
])
def test_operaciones_de_plantillas(contrato, ruta, metodo, operacion, exito):
    endpoint = contrato["paths"][ruta][metodo]
    assert endpoint["operationId"] == operacion
    assert endpoint["security"] == [{"bearerAuth": []}]
    assert {exito, "400", "401", "403", "404", "409", "422", "500"} <= endpoint["responses"].keys()
    respuesta = endpoint["responses"][exito]["content"]["application/json"]["schema"]
    if operacion == "listarPlantillas":
        assert respuesta["type"] == "array"
        respuesta = respuesta["items"]
        filtro = next(p for p in endpoint["parameters"] if p["name"] == "incluirArchivadas")
        assert filtro["schema"]["default"] is False
    assert respuesta["$ref"] == "#/components/schemas/Plantilla"


def test_datos_de_creacion(contrato):
    endpoint = contrato["paths"][BASE]["post"]
    cuerpo = endpoint["requestBody"]
    assert cuerpo["required"] is True
    assert cuerpo["content"]["application/json"]["schema"]["$ref"] == "#/components/schemas/PlantillaRequest"
    entrada = contrato["components"]["schemas"]["PlantillaRequest"]
    campos = entrada["properties"]
    assert set(entrada["required"]) == {"nombre", "categoria", "descripcionContenido", "alergenos", "valorReferencia"}
    for campo, limite in [("nombre", 60), ("descripcionContenido", 200)]:
        assert campos[campo]["minLength"] == 1
        assert campos[campo]["maxLength"] == limite
    assert campos["valorReferencia"]["type"] == "integer"
    assert campos["valorReferencia"]["minimum"] == 1
    assert campos["categoria"]["$ref"] == "#/components/schemas/Categoria"
    assert campos["alergenos"]["items"]["$ref"] == "#/components/schemas/Alergeno"
    assert campos["alergenos"]["minItems"] == 1
    assert campos["alergenos"]["uniqueItems"] is True


def test_datos_de_salida(contrato):
    partes = contrato["components"]["schemas"]["Plantilla"]["allOf"]
    assert {"$ref": "#/components/schemas/PlantillaRequest"} in partes
    salida = next(p for p in partes if "properties" in p)
    assert {"plantillaId", "archivada", "creadaEn", "actualizadaEn"} <= set(salida["required"])
    assert salida["properties"]["plantillaId"]["format"] == "uuid"
    assert salida["properties"]["archivada"]["type"] == "boolean"
    for marca in ["creadaEn", "actualizadaEn"]:
        assert salida["properties"][marca]["format"] == "date-time"
