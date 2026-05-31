import pytest

from dataroute.errors import PipelineConfigError
from dataroute.secrets import EnvSecretResolver, resolve_config


def test_resolves_kv_reference(monkeypatch):
    monkeypatch.setenv("DATAROUTE_SECRET_DB_PASSWORD", "s3cret")
    out = resolve_config({"host": "localhost", "password": "kv:db-password"}, EnvSecretResolver())
    assert out == {"host": "localhost", "password": "s3cret"}


def test_literals_and_non_strings_pass_through():
    cfg = {"host": "localhost", "port": 5432, "flag": True, "note": "kvnot"}
    assert resolve_config(cfg, EnvSecretResolver()) == cfg


def test_nested_resolution(monkeypatch):
    monkeypatch.setenv("DATAROUTE_SECRET_TOKEN", "tok")
    out = resolve_config(
        {"auth": {"token": "kv:token"}, "hosts": ["a", "kv:token"]}, EnvSecretResolver()
    )
    assert out["auth"]["token"] == "tok"
    assert out["hosts"] == ["a", "tok"]


def test_does_not_mutate_input(monkeypatch):
    monkeypatch.setenv("DATAROUTE_SECRET_X", "v")
    cfg = {"a": "kv:x"}
    resolve_config(cfg, EnvSecretResolver())
    assert cfg == {"a": "kv:x"}


def test_no_in_string_interpolation():
    cfg = {"dsn": "host=kv:x"}
    assert resolve_config(cfg, EnvSecretResolver()) == cfg


def test_normalization_uppercases_and_replaces_non_alnum(monkeypatch):
    monkeypatch.setenv("DATAROUTE_SECRET_SF_SECRET", "z")
    out = resolve_config({"p": "kv:sf.secret"}, EnvSecretResolver())
    assert out["p"] == "z"


def test_missing_secret_raises(monkeypatch):
    monkeypatch.delenv("DATAROUTE_SECRET_MISSING", raising=False)
    with pytest.raises(PipelineConfigError, match="DATAROUTE_SECRET_MISSING"):
        resolve_config({"p": "kv:missing"}, EnvSecretResolver())
