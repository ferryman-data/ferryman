from fastapi.testclient import TestClient

from dataroute.api.app import create_app


def test_health_ok():
    client = TestClient(create_app(session_secret="test-secret"))
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
