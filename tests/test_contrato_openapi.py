from pathlib import Path

import pytest
import yaml
from openapi_spec_validator import validate


@pytest.fixture(scope="module")
def contrato():
    ruta = Path(__file__).resolve().parents[1] / "docs" / "openapi.yaml"
    return yaml.safe_load(ruta.read_text(encoding="utf-8"))


def test_openapi_valido(contrato):
    assert contrato["openapi"] == "3.0.3"
    validate(contrato)


def test_version_servidores_y_sesion(contrato):
    assert contrato["info"]["version"] == "1.0.1"
    assert contrato["servers"]
    assert all(s["url"].endswith("/api/v1") for s in contrato["servers"])
    assert "`sid`" in contrato["components"]["securitySchemes"]["bearerAuth"]["description"]


def test_cantidad_operaciones(contrato):
    metodos = {"get", "post", "put", "patch", "delete"}
    assert sum(m in metodos for p in contrato["paths"].values() for m in p) == 49


def test_esquemas_publicacion(contrato):
    esquemas = contrato["components"]["schemas"]
    base = esquemas["PublicacionBase"]
    assert set(base["required"]) == {
        "publicacionId", "comercio", "categoria", "nombre", "ventana",
        "bolsasDisponibles", "precioRemate", "valorMinimoGarantizado",
        "descuentoPorcentaje",
    }
    assert set(base["properties"]) == set(base["required"]) | {"distanciaMetros"}
    assert base["properties"]["bolsasDisponibles"]["minimum"] == 0
    cercana = esquemas["PublicacionCercana"]["allOf"]
    assert cercana[0] == {"$ref": "#/components/schemas/PublicacionBase"}
    assert cercana[1]["required"] == ["distanciaMetros"]
    assert cercana[1]["properties"]["bolsasDisponibles"]["minimum"] == 1
    detalle = esquemas["DetallePublicacion"]
    assert "#/components/schemas/PublicacionCercana" not in str(detalle)
    assert detalle["allOf"][0] == {"$ref": "#/components/schemas/PublicacionBase"}


def test_detalle_publico_con_comuna_opcional(contrato):
    detalle = contrato["paths"]["/publicaciones/{publicacionId}"]["get"]
    assert detalle["security"] == []
    comuna = next(p for p in detalle["parameters"] if p["name"] == "comuna")
    assert comuna["in"] == "query"
    assert comuna["required"] is False
    assert comuna["schema"] == {"$ref": "#/components/schemas/Comuna"}


def test_pedido_reembolso_y_liquidacion(contrato):
    esquemas = contrato["components"]["schemas"]
    items = esquemas["Pedido"]["properties"]["items"]
    assert items["minItems"] == 0
    assert items["maxItems"] == 3
    assert esquemas["Reembolso"]["properties"]["intentos"]["minimum"] == 0
    intentos = esquemas["RetiroFondos"]["properties"]["intentos"]
    assert intentos["type"] == "array"
    assert intentos["items"] == {"$ref": "#/components/schemas/IntentoTransferencia"}
    assert "COBRO_DUPLICADO_100" in esquemas["MotivoReembolso"]["enum"]
    assert "estadoReembolso" not in esquemas["LiquidacionNoRetiro"]["required"]


def test_ejemplos_conflicto_verificacion_email(contrato):
    operacion = contrato["paths"]["/auth/verificacion-email/confirmar"]["post"]
    contenido = operacion["responses"]["409"]["content"]["application/json"]
    assert "example" not in contenido
    ejemplos = contenido["examples"]
    assert ejemplos["enlaceYaUsado"]["value"] == {
        "code": "ENLACE_YA_USADO",
        "message": "Este enlace ya fue utilizado; solicita uno nuevo",
        "details": [],
        "timestamp": "2026-10-09T18:20:00-03:00",
    }
    assert ejemplos["emailYaRegistrado"]["value"] == {
        "code": "EMAIL_YA_REGISTRADO",
        "message": "El correo ya está registrado",
        "details": [],
        "timestamp": "2026-10-09T18:20:00-03:00",
    }
