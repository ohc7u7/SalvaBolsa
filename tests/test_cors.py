import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.mark.parametrize("origin, allowed", [
    ("http://localhost:5173", True),
    ("http://127.0.0.1:5173", True),
    ("https://otro.example", False),
])
def test_preflight_web(origin, allowed):
    with TestClient(app) as client:
        response = client.options("/openapi.json", headers={
            "Origin": origin,
            "Access-Control-Request-Method": "PATCH",
            "Access-Control-Request-Headers": "authorization,content-type,x-idempotency-key",
        })
    assert response.status_code == (200 if allowed else 400)
    assert response.headers.get("access-control-allow-origin") == (origin if allowed else None)
