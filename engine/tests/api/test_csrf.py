import pytest
from fastapi.testclient import TestClient

from dataroute.api.app import CSRF_HEADER, create_app


@pytest.fixture
def bare_client(api_engine, fernet_key):
    # What a cross-site HTML form can send: no custom headers.
    return TestClient(
        create_app(engine=api_engine, session_secret="test-secret", secret_key=fernet_key),
        base_url="https://testserver",
    )


def _login(c, user):
    return c.post("/auth/login", json={"email": user.email, "password": user.password},
                  headers={CSRF_HEADER: "1"})


def test_a_state_change_without_the_header_is_refused(bare_client, user):
    # L-11: body-less POSTs (trigger, pause, logout, /test) accepted form-encoded cross-site
    # posts; SameSite=Lax was the only defence, and it admits any same-site origin.
    assert _login(bare_client, user).status_code == 200
    for method, path in [
        ("POST", "/auth/logout"), ("POST", "/pipelines/00000000-0000-0000-0000-000000000000/pause"),
        ("PATCH", "/users/00000000-0000-0000-0000-000000000000"),
        ("DELETE", "/connections/00000000-0000-0000-0000-000000000000"),
    ]:
        r = bare_client.request(method, path)
        assert r.status_code == 403, (method, path)
        assert CSRF_HEADER in r.json()["detail"]
    assert bare_client.get("/me").status_code == 200


def test_login_without_the_header_is_refused(bare_client, user):
    r = bare_client.post("/auth/login", json={"email": user.email, "password": user.password})
    assert r.status_code == 403


def test_reads_need_no_header(bare_client):
    assert bare_client.get("/health").status_code == 200
