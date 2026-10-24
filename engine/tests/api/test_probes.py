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



def _metric(name, **labels):
    from prometheus_client import REGISTRY

    return REGISTRY.get_sample_value(name, labels) or 0


def test_requests_are_counted_by_route_template_not_path(api_engine):
    # A path label would make a series per pipeline id.
    client = TestClient(create_app(engine=api_engine, session_secret="test-secret"))
    route = "/pipelines/{pipeline_id}"
    before = _metric("dataroute_http_requests_total", method="GET", route=route, status="401")
    timed = _metric("dataroute_http_request_duration_seconds_count", method="GET", route=route)
    client.get("/pipelines/123e4567-e89b-12d3-a456-426614174000")
    client.get("/pipelines/00000000-0000-0000-0000-000000000001")
    assert _metric("dataroute_http_requests_total", method="GET", route=route, status="401") == before + 2
    assert _metric("dataroute_http_request_duration_seconds_count", method="GET", route=route) == timed + 2


def test_a_request_refused_before_routing_is_counted_as_unmatched(api_engine):
    client = TestClient(create_app(engine=api_engine, session_secret="test-secret"))
    before = _metric("dataroute_http_requests_total", method="POST", route="unmatched", status="403")
    client.post("/auth/logout")  # no CSRF header: refused before any route runs
    assert _metric("dataroute_http_requests_total", method="POST", route="unmatched", status="403") == before + 1
