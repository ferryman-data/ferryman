import pytest
from sqlalchemy import create_engine

from ferryman import VERSION
from ferryman.api.app import create_app
from ferryman.config import PUBLISHED_SESSION_SECRETS


@pytest.fixture
def engine():
    return create_engine("sqlite://")


def test_refuses_to_start_without_a_session_secret(engine, monkeypatch):
    # H-13: with FERRYMAN_API_SESSION_SECRET unset, sessions were signed with the public
    # default "dev-insecure-change-me", so anyone could forge {"user_id": ...} for any user.
    monkeypatch.delenv("FERRYMAN_API_SESSION_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="FERRYMAN_API_SESSION_SECRET"):
        create_app(engine=engine)


@pytest.mark.parametrize("secret", sorted(PUBLISHED_SESSION_SECRETS))
def test_refuses_a_published_session_secret(engine, monkeypatch, secret):
    # From the environment, Settings refuses it (tests/test_config.py); passed in, the app does.
    monkeypatch.setenv("FERRYMAN_API_SESSION_SECRET", secret)
    with pytest.raises(ValueError, match="api_session_secret"):
        create_app(engine=engine)
    monkeypatch.setenv("FERRYMAN_API_SESSION_SECRET", "a-real-deployment-secret")
    with pytest.raises(RuntimeError, match="FERRYMAN_API_SESSION_SECRET"):
        create_app(engine=engine, session_secret=secret)


def test_the_development_flag_starts_the_api_with_a_published_secret(engine, monkeypatch):
    monkeypatch.setenv("FERRYMAN_API_SESSION_SECRET", "dev-session-secret-change-me")
    monkeypatch.setenv("FERRYMAN_ALLOW_PUBLISHED_SECRETS", "true")
    assert create_app(engine=engine) is not None


def test_starts_with_a_configured_secret(engine, monkeypatch):
    monkeypatch.setenv("FERRYMAN_API_SESSION_SECRET", "a-real-deployment-secret")
    assert create_app(engine=engine) is not None


# The web image serves the API under /api with the prefix stripped, so a docs page that asks for
# /openapi.json (absolute) got the SPA's index.html there: /api/docs was a blank page. Relative
# URLs resolve under whatever prefix the page was reached through.
@pytest.mark.parametrize("script", ["swagger-init.js", "redoc-init.js"])
def test_the_docs_pages_load_the_spec_by_a_relative_url(client, script):
    r = client.get(f"/docs-assets/{script}")
    assert r.status_code == 200
    assert "'openapi.json'" in r.text
    assert "/openapi.json" not in r.text


def test_the_spec_sends_try_it_out_requests_beside_itself(client):
    # With no servers entry, OpenAPI's default server is "/", the host's root: behind the web
    # image every request from the docs page went to the SPA.
    spec = client.get("/openapi.json").json()
    assert spec["servers"] == [{"url": "."}]
    assert "/docs" not in spec["paths"] and "/redoc" not in spec["paths"]


def test_the_spec_carries_the_product_version(client):
    assert client.get("/openapi.json").json()["info"]["version"] == VERSION
