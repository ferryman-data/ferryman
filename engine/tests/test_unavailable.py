import pytest

from tests.conftest import unavailable


def _outcome(kind="DOCKER", reason="something is missing", **kwargs):
    try:
        unavailable(kind, reason, **kwargs)
    except pytest.skip.Exception as exc:
        return "skipped", str(exc)
    except pytest.fail.Exception as exc:
        return "failed", str(exc)
    return "returned", ""


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for kind in ("DOCKER", "MSSQL"):
        monkeypatch.delenv(f"DATAROUTE_REQUIRE_{kind}", raising=False)
        monkeypatch.delenv(f"DATAROUTE_ALLOW_SKIP_{kind}", raising=False)


def test_something_not_installed_skips_on_a_dev_machine():
    assert _outcome(reason="pyodbc is not installed")[0] == "skipped"


def test_something_not_installed_fails_where_it_is_required():
    # CI sets REQUIRE so a broken setup cannot pass green.
    import os

    os.environ["DATAROUTE_REQUIRE_DOCKER"] = "1"
    try:
        kind, message = _outcome(reason="testcontainers not installed")
    finally:
        del os.environ["DATAROUTE_REQUIRE_DOCKER"]
    assert kind == "failed"
    assert "DATAROUTE_REQUIRE_DOCKER" in message


def test_something_installed_but_not_answering_fails_loudly_by_default(monkeypatch):
    kind, message = _outcome(reason="Postgres container unavailable (is Docker running?): refused", broken=True)

    assert kind == "failed"
    assert "is Docker running" in message
    assert "DATAROUTE_ALLOW_SKIP_DOCKER" in message


def test_the_opt_out_turns_that_failure_back_into_a_skip(monkeypatch):
    monkeypatch.setenv("DATAROUTE_ALLOW_SKIP_DOCKER", "1")
    assert _outcome(reason="Docker is down", broken=True)[0] == "skipped"


def test_requiring_it_beats_the_opt_out(monkeypatch):
    monkeypatch.setenv("DATAROUTE_ALLOW_SKIP_DOCKER", "1")
    monkeypatch.setenv("DATAROUTE_REQUIRE_DOCKER", "1")
    assert _outcome(reason="Docker is down", broken=True)[0] == "failed"


def test_the_opt_out_is_per_kind(monkeypatch):
    monkeypatch.setenv("DATAROUTE_ALLOW_SKIP_DOCKER", "1")
    assert _outcome(kind="MSSQL", reason="SQL Server is down", broken=True)[0] == "failed"
