import uuid
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from ferryman import cloud
from ferryman.db.models.cloud_credential import CloudCredential
from ferryman.db.models.secret import Secret
from ferryman.db.models.tenant import Tenant
from ferryman.errors import PipelineConfigError
from ferryman.secrets import (
    ChainedSecretResolver,
    DbSecretResolver,
    EnvSecretResolver,
    build_secret_resolver,
    resolve_config,
    resolve_connection,
    secret_fields,
)

_SCHEMA = {
    "type": "object",
    "properties": {
        "host": {"type": "string"},
        "port": {"type": "integer"},
        "password": {"type": "string", "x-secret": True},
        "token": {"type": "string", "x-secret": True},
    },
}
_TENANT = uuid.uuid4()


def _resolve(config, resolver=None, schema=_SCHEMA, tenant_id=_TENANT):
    return resolve_config(config, resolver or EnvSecretResolver(), config_schema=schema, tenant_id=tenant_id)


def test_secret_fields_are_the_x_secret_properties():
    assert secret_fields(_SCHEMA) == {"password", "token"}


def test_secret_fields_without_a_schema_is_empty():
    assert secret_fields(None) == set()
    assert secret_fields({}) == set()


def test_resolves_kv_reference(monkeypatch):
    monkeypatch.setenv("FERRYMAN_SECRET_DB_PASSWORD", "s3cret")
    out = _resolve({"host": "localhost", "password": "kv:db-password"})
    assert out == {"host": "localhost", "password": "s3cret"}


def test_literals_and_non_strings_pass_through():
    cfg = {"host": "localhost", "port": 5432, "flag": True, "note": "kvnot"}
    assert _resolve(cfg) == cfg


def test_kv_reference_in_a_non_secret_field_is_not_resolved(monkeypatch):
    # Resolving a ref into e.g. `host` would echo the plaintext back through driver errors
    # ("could not translate host name ..."), turning any config field into a decryption oracle.
    monkeypatch.setenv("FERRYMAN_SECRET_DB_PASSWORD", "s3cret")
    cfg = {"host": "kv:db-password", "nested": {"x": "kv:db-password"}}
    assert _resolve(cfg) == cfg


def test_nothing_is_resolved_without_a_schema(monkeypatch):
    monkeypatch.setenv("FERRYMAN_SECRET_DB_PASSWORD", "s3cret")
    cfg = {"password": "kv:db-password"}
    assert _resolve(cfg, schema=None) == cfg


def test_does_not_mutate_input(monkeypatch):
    monkeypatch.setenv("FERRYMAN_SECRET_X", "v")
    cfg = {"password": "kv:x"}
    _resolve(cfg)
    assert cfg == {"password": "kv:x"}


def test_no_in_string_interpolation():
    cfg = {"password": "host=kv:x"}
    assert _resolve(cfg) == cfg


def test_normalization_uppercases_and_replaces_non_alnum(monkeypatch):
    monkeypatch.setenv("FERRYMAN_SECRET_SF_SECRET", "z")
    assert _resolve({"password": "kv:sf.secret"})["password"] == "z"


def test_missing_secret_raises(monkeypatch):
    monkeypatch.delenv("FERRYMAN_SECRET_MISSING", raising=False)
    with pytest.raises(PipelineConfigError, match="FERRYMAN_SECRET_MISSING"):
        _resolve({"password": "kv:missing"})


def test_env_resolver_refuses_the_secret_store_master_key(monkeypatch):
    # kv:key maps to FERRYMAN_SECRET_KEY, which is Settings.secret_key — the Fernet key that
    # decrypts every row in `secrets`. It must never be handed to a connector.
    monkeypatch.setenv("FERRYMAN_SECRET_KEY", Fernet.generate_key().decode())
    with pytest.raises(PipelineConfigError, match="reserved"):
        _resolve({"password": "kv:key"})


# --- DbSecretResolver (encrypted secrets table) ---


def _store(session, tenant_id, fernet, plaintext):
    secret = Secret(tenant_id=tenant_id, name="cred", ciphertext=fernet.encrypt(plaintext.encode()))
    session.add(secret)
    session.commit()
    return secret


def _other_tenant(session):
    other = Tenant(id=uuid.uuid4(), name="other")
    session.add(other)
    session.commit()
    return other


def test_db_resolver_resolves(session, tenant):
    f = Fernet(Fernet.generate_key())
    secret = _store(session, tenant.id, f, "s3cret")
    assert DbSecretResolver(session, f).resolve(secret.id.hex, tenant.id) == "s3cret"


def test_db_resolver_via_resolve_config(session, tenant):
    f = Fernet(Fernet.generate_key())
    secret = _store(session, tenant.id, f, "pw")
    out = _resolve(
        {"host": "h", "password": f"kv:{secret.id.hex}"},
        resolver=DbSecretResolver(session, f),
        tenant_id=tenant.id,
    )
    assert out == {"host": "h", "password": "pw"}


def test_db_resolver_refuses_another_tenants_secret(session, tenant):
    f = Fernet(Fernet.generate_key())
    theirs = _store(session, _other_tenant(session).id, f, "their-secret")
    with pytest.raises(PipelineConfigError, match="unresolved"):
        DbSecretResolver(session, f).resolve(theirs.id.hex, tenant.id)


def test_db_resolver_missing_secret_raises(session, tenant):
    f = Fernet(Fernet.generate_key())
    with pytest.raises(PipelineConfigError, match="unresolved"):
        DbSecretResolver(session, f).resolve(uuid.uuid4().hex, tenant.id)


def test_db_resolver_invalid_key_raises(session, tenant):
    f = Fernet(Fernet.generate_key())
    with pytest.raises(PipelineConfigError, match="valid secret id"):
        DbSecretResolver(session, f).resolve("not-a-uuid", tenant.id)


def test_db_resolver_reports_a_secret_it_cannot_decrypt_as_config(session, tenant):
    # L-05: a secret written under another key (the key was rotated) raised InvalidToken,
    # so the run ended FAILED and was retried against a key that will never work.
    secret = _store(session, tenant.id, Fernet(Fernet.generate_key()), "pw")
    with pytest.raises(PipelineConfigError, match="cannot be decrypted"):
        DbSecretResolver(session, Fernet(Fernet.generate_key())).resolve(secret.id.hex, tenant.id)


def test_the_worker_resolver_names_the_undecryptable_secret_not_the_env_fallback(session, tenant):
    secret = _store(session, tenant.id, Fernet(Fernet.generate_key()), "pw")
    resolver = build_secret_resolver(session, Fernet.generate_key().decode())
    with pytest.raises(PipelineConfigError, match="cannot be decrypted"):
        resolver.resolve(secret.id.hex, tenant.id)


# --- ChainedSecretResolver + build_secret_resolver (worker wiring) ---


def test_chained_resolver_db_then_env(session, tenant, monkeypatch):
    f = Fernet(Fernet.generate_key())
    secret = _store(session, tenant.id, f, "fromdb")
    monkeypatch.setenv("FERRYMAN_SECRET_DB_PASSWORD", "fromenv")
    chained = ChainedSecretResolver(DbSecretResolver(session, f), EnvSecretResolver())
    assert chained.resolve(secret.id.hex, tenant.id) == "fromdb"  # uuid ref -> db
    assert chained.resolve("db-password", tenant.id) == "fromenv"  # name ref -> db fails -> env


def test_chained_resolver_does_not_leak_another_tenants_secret(session, tenant):
    f = Fernet(Fernet.generate_key())
    theirs = _store(session, _other_tenant(session).id, f, "their-secret")
    chained = ChainedSecretResolver(DbSecretResolver(session, f), EnvSecretResolver())
    with pytest.raises(PipelineConfigError):
        chained.resolve(theirs.id.hex, tenant.id)


def test_chained_resolver_unresolved_raises(session, tenant):
    f = Fernet(Fernet.generate_key())
    chained = ChainedSecretResolver(DbSecretResolver(session, f), EnvSecretResolver())
    with pytest.raises(PipelineConfigError):
        chained.resolve("not-a-uuid-and-no-env", tenant.id)


def test_build_secret_resolver(session):
    assert isinstance(build_secret_resolver(session, None), EnvSecretResolver)
    key = Fernet.generate_key().decode()
    assert isinstance(build_secret_resolver(session, key), ChainedSecretResolver)


# --- resolve_connection (a connection's own secrets, or a cloud sign-in) ---


def _pg(cloud_database=cloud.POSTGRES):
    return SimpleNamespace(
        config_schema=_SCHEMA,
        cloud_database=cloud_database,
        cloud_replaces=("password",),
        cloud_token=None,
    )


_AZURE_CFG = {"host": "prod.postgres.database.azure.com", "user": "app", "sslmode": "require"}


def _cloud_credential(session, tenant_id, fernet, provider="azure"):
    secret = _store(session, tenant_id, fernet, "cloud-secret")
    settings = (
        {"directory_id": "contoso.onmicrosoft.com", "client_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}
        if provider == "azure"
        else {"access_key_id": "AKIAIOSFODNN7EXAMPLE", "region": "eu-west-1"}
    )
    row = CloudCredential(
        tenant_id=tenant_id,
        name=f"c-{uuid.uuid4().hex[:6]}",
        provider=provider,
        settings=settings,
        secret_id=secret.id,
        access_roles=[],
    )
    session.add(row)
    session.commit()
    return row


def test_a_connection_without_a_credential_resolves_as_before(session, tenant):
    f = Fernet(Fernet.generate_key())
    secret = _store(session, tenant.id, f, "pw")
    out = resolve_connection(
        {"host": "h", "password": f"kv:{secret.id.hex}"},
        None,
        DbSecretResolver(session, f),
        session,
        connector=_pg(),
        tenant_id=tenant.id,
    )
    assert out == {"host": "h", "password": "pw"}


def test_a_credential_s_token_goes_to_the_connector(session, tenant, monkeypatch):
    f = Fernet(Fernet.generate_key())
    credential = _cloud_credential(session, tenant.id, f)
    asked = []

    def token(database, provider, settings, secret, config):
        asked.append((database, provider, settings, secret, config["host"]))
        return "the-token"

    monkeypatch.setattr(cloud, "database_token", token)
    connector = _pg()
    out = resolve_connection(
        _AZURE_CFG, credential.id, DbSecretResolver(session, f), session, connector=connector, tenant_id=tenant.id
    )
    # The token goes to the connector, never into a config.
    assert out == _AZURE_CFG
    assert connector.cloud_token == "the-token"
    assert asked == [("postgres", "azure", credential.settings, "cloud-secret", _AZURE_CFG["host"])]


def test_a_credential_s_renewal_makes_a_fresh_token_without_the_session(session, tenant, monkeypatch):
    # A read longer than a token's life renews it from another thread, after the session has
    # moved on: the renewal has what it needs already.
    f = Fernet(Fernet.generate_key())
    credential = _cloud_credential(session, tenant.id, f)
    tokens = iter(["first", "second"])
    monkeypatch.setattr(cloud, "database_token", lambda database, provider, settings, secret, config: next(tokens))
    connector = _pg()
    resolve_connection(
        _AZURE_CFG, credential.id, DbSecretResolver(session, f), session, connector=connector, tenant_id=tenant.id
    )
    session.close()
    assert connector.cloud_token == "first"
    assert connector.renew_cloud_token() == "second"


def test_a_config_the_credential_may_not_sign_in_to_is_a_config_error(session, tenant, monkeypatch):
    f = Fernet(Fernet.generate_key())
    credential = _cloud_credential(session, tenant.id, f)
    monkeypatch.setattr(cloud, "database_token", lambda *a: pytest.fail("no token for a refused config"))
    for config in ({**_AZURE_CFG, "sslmode": "prefer"}, {**_AZURE_CFG, "host": "db.example.com"}):
        with pytest.raises(PipelineConfigError):
            resolve_connection(
                config, credential.id, DbSecretResolver(session, f), session, connector=_pg(), tenant_id=tenant.id
            )
    with pytest.raises(PipelineConfigError, match="can't sign in"):
        resolve_connection(
            _AZURE_CFG,
            credential.id,
            DbSecretResolver(session, f),
            session,
            connector=_pg(cloud_database=None),
            tenant_id=tenant.id,
        )


def test_another_tenants_credential_reads_as_missing(session, tenant):
    f = Fernet(Fernet.generate_key())
    theirs = _cloud_credential(session, _other_tenant(session).id, f)
    with pytest.raises(PipelineConfigError, match="no longer exists"):
        resolve_connection(
            _AZURE_CFG, theirs.id, DbSecretResolver(session, f), session, connector=_pg(), tenant_id=tenant.id
        )


def test_a_password_and_a_credential_are_refused_together_on_connect(session, tenant):
    f = Fernet(Fernet.generate_key())
    credential = _cloud_credential(session, tenant.id, f)
    with pytest.raises(PipelineConfigError, match="not both"):
        resolve_connection(
            {**_AZURE_CFG, "password": "p"},
            credential.id,
            DbSecretResolver(session, f),
            session,
            connector=_pg(),
            tenant_id=tenant.id,
        )


def test_an_s3_connection_gets_keys_to_sign_with_never_a_token(session, tenant, monkeypatch):
    from ferryman.connectors.sources.s3 import S3Source

    f = Fernet(Fernet.generate_key())
    credential = _cloud_credential(session, tenant.id, f, provider="aws")
    made = iter([cloud.AwsKeys("A1", "s1"), cloud.AwsKeys("A2", "s2")])
    asked = []

    def keys(provider, settings, secret, config):
        asked.append((provider, settings, secret, config))
        return next(made)

    monkeypatch.setattr(cloud, "s3_keys", keys)
    connector = S3Source()
    config = {"region": "eu-west-1", "bucket": "data"}
    out = resolve_connection(
        config, credential.id, DbSecretResolver(session, f), session, connector=connector, tenant_id=tenant.id
    )
    session.close()
    assert out == config
    assert (connector.cloud_keys, connector.cloud_token) == (cloud.AwsKeys("A1", "s1"), None)
    # The renewal has what it needs already, as a token's does.
    assert connector.renew_cloud_keys() == cloud.AwsKeys("A2", "s2")
    assert asked[0] == ("aws", credential.settings, "cloud-secret", config)
