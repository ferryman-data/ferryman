import sqlalchemy as sa
from fastapi.testclient import TestClient

from dataroute.api.app import create_app


def test_livez_answers_without_the_database():
    # Nothing listens on port 1: liveness must not depend on the database, or an outage
    # would restart every API replica.
    unreachable = sa.create_engine("postgresql://dataroute@127.0.0.1:1/dataroute")
    client = TestClient(create_app(engine=unreachable, session_secret="test-secret"))
    resp = client.get("/livez")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_readyz_is_ok_while_the_database_answers(api_engine):
    client = TestClient(create_app(engine=api_engine, session_secret="test-secret"))
    resp = client.get("/readyz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_readyz_is_503_when_the_database_is_unreachable():
    unreachable = sa.create_engine("postgresql://dataroute@127.0.0.1:1/dataroute")
    client = TestClient(create_app(engine=unreachable, session_secret="test-secret"))
    resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json() == {"status": "unavailable"}

