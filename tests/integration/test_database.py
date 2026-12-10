"""PostgreSQL-backed readiness integration check (CI starts the service first)."""

from fastapi.testclient import TestClient

from eeo.main import app


def test_readiness_checks_postgresql() -> None:
    """Readiness succeeds after PostgreSQL is available."""
    with TestClient(app) as client:
        response = client.get("/api/v1/health/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready"}
