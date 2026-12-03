import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openapi_spec_validator import validate

from app.main import app


def test_arranque():
    with TestClient(app) as client:
        response = client.get("/openapi.json")
    assert response.status_code == 200
    assert response.json()["info"]["title"] == "Salva Bolsa API"


def test_contrato_de_referencia():
    path = Path(__file__).resolve().parents[1] / "contracts/salvabolsa.openapi.json"
    if not path.is_file():
        pytest.skip("Contrato de referencia local no disponible")
    spec = json.loads(path.read_text(encoding="utf-8-sig"))
    validate(spec)
    assert spec["info"]["version"] == "1.0.0"

