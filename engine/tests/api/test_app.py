import pytest
from sqlalchemy import create_engine

from dataroute.api.app import create_app


@pytest.fixture
def engine():
    return create_engine("sqlite://")


def test_refuses_to_start_without_a_session_secret(engine, monkeypatch):
    # H-13: with DATAROUTE_API_SESSION_SECRET unset, sessions were signed with the public
    # default "dev-insecure-change-me", so anyone could forge {"user_id": ...} for any user.
    monkeypatch.delenv("DATAROUTE_API_SESSION_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="DATAROUTE_API_SESSION_SECRET"):
        create_app(engine=engine)


def test_refuses_the_old_published_default(engine, monkeypatch):
    monkeypatch.setenv("DATAROUTE_API_SESSION_SECRET", "dev-insecure-change-me")
    with pytest.raises(RuntimeError, match="DATAROUTE_API_SESSION_SECRET"):
        create_app(engine=engine)


def test_starts_with_a_configured_secret(engine, monkeypatch):
    monkeypatch.setenv("DATAROUTE_API_SESSION_SECRET", "a-real-deployment-secret")
    assert create_app(engine=engine) is not None
