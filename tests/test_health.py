"""Basic HTTP health endpoint checks."""

from fastapi.testclient import TestClient

from eeo.main import app


def test_liveness_is_independent_of_database() -> None:
    """Liveness confirms process health without disclosing dependency state."""
    with TestClient(app) as client:
        response = client.get("/api/v1/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "live"}


def test_openapi_is_available() -> None:
    """FastAPI exposes the generated API description."""
    response = TestClient(app).get("/openapi.json")

    assert response.status_code == 200
    assert "/api/v1/health/ready" in response.json()["paths"]
