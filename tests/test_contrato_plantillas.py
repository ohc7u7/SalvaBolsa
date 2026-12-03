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
