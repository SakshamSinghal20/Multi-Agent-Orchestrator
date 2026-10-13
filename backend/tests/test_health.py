from fastapi.testclient import TestClient

from app.main import app


def test_health_reports_database_and_ollama_ok(monkeypatch):
    monkeypatch.setattr("app.main.model_available", lambda: True)
    response = TestClient(app).get("/health")
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "ok", "database": "ok", "ollama": "ok"}


def test_health_reports_missing_model(monkeypatch):
    monkeypatch.setattr("app.main.model_available", lambda: False)
    response = TestClient(app).get("/health")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "database": "ok", "ollama": "model unavailable"}
