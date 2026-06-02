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


# --- DbSecretResolver (encrypted secrets table) ---

import uuid  # noqa: E402

from cryptography.fernet import Fernet  # noqa: E402

from dataroute.db.models.secret import Secret  # noqa: E402
from dataroute.secrets import DbSecretResolver  # noqa: E402


def _store(session, tenant, fernet, plaintext):
    secret = Secret(tenant_id=tenant.id, name="cred", ciphertext=fernet.encrypt(plaintext.encode()))
    session.add(secret)
    session.commit()
    return secret


def test_db_resolver_resolves(session, tenant):
    f = Fernet(Fernet.generate_key())
    secret = _store(session, tenant, f, "s3cret")
    assert DbSecretResolver(session, f).resolve(secret.id.hex) == "s3cret"


def test_db_resolver_via_resolve_config(session, tenant):
    f = Fernet(Fernet.generate_key())
    secret = _store(session, tenant, f, "pw")
    out = resolve_config({"host": "h", "password": f"kv:{secret.id.hex}"}, DbSecretResolver(session, f))
    assert out == {"host": "h", "password": "pw"}


def test_db_resolver_missing_secret_raises(session):
    f = Fernet(Fernet.generate_key())
    with pytest.raises(PipelineConfigError, match="unresolved"):
        DbSecretResolver(session, f).resolve(uuid.uuid4().hex)


def test_db_resolver_invalid_key_raises(session):
    f = Fernet(Fernet.generate_key())
    with pytest.raises(PipelineConfigError, match="valid secret id"):
        DbSecretResolver(session, f).resolve("not-a-uuid")


# --- ChainedSecretResolver + build_secret_resolver (worker wiring) ---

from dataroute.secrets import ChainedSecretResolver, build_secret_resolver  # noqa: E402


def test_chained_resolver_db_then_env(session, tenant, monkeypatch):
    f = Fernet(Fernet.generate_key())
    secret = _store(session, tenant, f, "fromdb")
    monkeypatch.setenv("DATAROUTE_SECRET_DB_PASSWORD", "fromenv")
    chained = ChainedSecretResolver(DbSecretResolver(session, f), EnvSecretResolver())
    assert chained.resolve(secret.id.hex) == "fromdb"   # uuid ref -> db
    assert chained.resolve("db-password") == "fromenv"  # name ref -> db fails -> env


def test_chained_resolver_unresolved_raises(session):
    f = Fernet(Fernet.generate_key())
    chained = ChainedSecretResolver(DbSecretResolver(session, f), EnvSecretResolver())
    with pytest.raises(PipelineConfigError):
        chained.resolve("not-a-uuid-and-no-env")


def test_build_secret_resolver(session):
    assert isinstance(build_secret_resolver(session, None), EnvSecretResolver)
    key = Fernet.generate_key().decode()
    assert isinstance(build_secret_resolver(session, key), ChainedSecretResolver)
