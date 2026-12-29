import io
import json
import urllib.error
import uuid

import pytest
from cryptography.fernet import Fernet

from ferryman import cloud, secret_stores
from ferryman.connectors import endpoints
from ferryman.db.models.cloud_credential import CloudCredential
from ferryman.db.models.secret import Secret
from ferryman.db.models.secret_store import SecretStore
from ferryman.db.models.tenant import Tenant
from ferryman.errors import CloudError, PipelineConfigError
from ferryman.secrets import DbSecretResolver, resolve_config

AZURE = {"directory_id": "11111111-2222-3333-4444-555555555555", "client_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}
SCHEMA = {"properties": {"host": {"type": "string"}, "password": {"type": "string", "x-secret": True}}}


class _Opener:
    def __init__(self, answer):
        self.answer = answer
        self.requests = []
        self.checked = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        if isinstance(self.answer, Exception):
            raise self.answer
        return io.BytesIO(json.dumps(self.answer).encode())


@pytest.fixture
def vault(monkeypatch):
    # Key Vault's answers as its REST reference gives them: no emulator of it is faithful.
    def answering(answer):
        opener = _Opener(answer)
        opener.checked = []
        monkeypatch.setattr(
            secret_stores, "check_endpoint", lambda host, port, https=False: opener.checked.append((host, port))
        )
        monkeypatch.setattr(secret_stores, "pinned_opener", lambda host, endpoint: opener)
        return opener

    return answering


def _refusal(status: int, code: str, message: str) -> urllib.error.HTTPError:
    body = io.BytesIO(json.dumps({"error": {"code": code, "message": message}}).encode())
    return urllib.error.HTTPError("https://v", status, "refused", None, body)  # type: ignore[arg-type]


def test_a_reference_names_a_store_and_a_secret():
    store_id = uuid.uuid4()
    value = secret_stores.ref(store_id, "warehouse-password")
    assert value == f"store:{store_id.hex}/warehouse-password"
    assert secret_stores.parse(value) == (store_id, "warehouse-password")


@pytest.mark.parametrize(
    "value",
    [
        "kv:abc",
        "store:abc/name",
        f"store:{uuid.uuid4().hex}/",
        f"store:{uuid.uuid4().hex}/under_score",
        f"store:{uuid.uuid4().hex}/a/b",
        f"store:{uuid.uuid4()}/name",
        f" store:{uuid.uuid4().hex}/name",
        None,
        7,
    ],
)
def test_anything_else_is_not_a_reference(value):
    assert secret_stores.parse(value) is None


def test_settings_keep_only_the_vault_and_the_hosts_identity():
    check = secret_stores.check_settings
    assert check("azure_key_vault", "host", {"vault": " Prod-Vault "}) == {"vault": "prod-vault"}
    assert check("azure_key_vault", "host", {"vault": "prod", "client_id": AZURE["client_id"]}) == {
        "vault": "prod",
        "client_id": AZURE["client_id"],
    }
    assert check("azure_key_vault", "credential", {"vault": "prod", "client_id": ""}) == {"vault": "prod"}


@pytest.mark.parametrize(
    ("sign_in", "settings", "said"),
    [
        ("host", {}, "vault must be"),
        ("host", {"vault": "ab"}, "vault must be"),
        ("host", {"vault": "1prod"}, "vault must be"),
        ("host", {"vault": "prod-"}, "vault must be"),
        ("host", {"vault": "pr--od"}, "vault must be"),
        ("host", {"vault": "prod.vault.azure.net"}, "vault must be"),
        ("host", {"vault": "evil.example/x"}, "vault must be"),
        ("host", {"vault": "a" * 25}, "vault must be"),
        ("host", {"vault": "prod", "url": "https://x"}, "Not a setting"),
        ("host", {"vault": "prod", "client_id": "nope"}, "client_id must be"),
        ("credential", {"vault": "prod", "client_id": AZURE["client_id"]}, "leave it out"),
        ("password", {"vault": "prod"}, "Unknown sign-in"),
    ],
)
def test_settings_that_are_refused(sign_in, settings, said):
    with pytest.raises(ValueError, match=said):
        secret_stores.check_settings("azure_key_vault", sign_in, settings)


def test_an_unknown_type_is_refused():
    with pytest.raises(ValueError, match="Unknown secret store type"):
        secret_stores.check_settings("hashicorp", "host", {"vault": "prod"})


def test_allowed_names_are_names_or_prefixes():
    assert secret_stores.check_allowed_names([" warehouse-* ", "crm-password", "crm-password"]) == [
        "crm-password",
        "warehouse-*",
    ]
    assert secret_stores.check_allowed_names(["*"]) == ["*"]
    for bad in ("", "a*b", "*a", "under_score", "a b", "a" * 128, None):
        with pytest.raises(ValueError, match="a secret's name"):
            secret_stores.check_allowed_names([bad])
    with pytest.raises(ValueError, match="at most 100"):
        secret_stores.check_allowed_names([f"n{i}" for i in range(101)])


def test_a_store_gives_out_only_what_it_lists():
    gives = secret_stores.gives_out
    assert gives(["crm-password"], "crm-password")
    assert not gives(["crm-password"], "crm-password-2")
    assert not gives(["crm-password"], "CRM-password")
    assert gives(["warehouse-*"], "warehouse-prod")
    assert gives(["warehouse-*"], "warehouse-")
    assert not gives(["warehouse-*"], "warehouse")
    assert gives(["*"], "anything")
    assert not gives([], "anything")


def test_a_secret_is_read_from_the_vaults_own_host(vault):
    opener = vault({"value": "p@ss", "id": "https://prod.vault.azure.net/secrets/db/1"})
    assert secret_stores.read_secret("Prod", {"vault": "prod"}, "tok", "db") == "p@ss"
    request, timeout = opener.requests[0]
    assert request.full_url == "https://prod.vault.azure.net/secrets/db?api-version=2025-07-01"
    assert request.get_method() == "GET"
    assert request.get_header("Authorization") == "Bearer tok"
    assert opener.checked == [("prod.vault.azure.net", 443)]
    assert timeout == endpoints.CONNECT_TIMEOUT_SECONDS


def test_a_missing_secret_is_a_config_error(vault):
    vault(_refusal(404, "SecretNotFound", "A secret with (name/id) db was not found in this key vault."))
    with pytest.raises(PipelineConfigError, match="The secret store 'Prod' has no secret named 'db'"):
        secret_stores.read_secret("Prod", {"vault": "prod"}, "tok", "db")


@pytest.mark.parametrize("status", [401, 403, 429, 500, 503])
def test_a_refusal_is_retried_and_says_the_vaults_reason(vault, status):
    vault(_refusal(status, "Forbidden", "Caller is not authorized to perform action\nInner detail"))
    with pytest.raises(CloudError) as raised:
        secret_stores.read_secret("Prod", {"vault": "prod"}, "tok", "db")
    assert str(raised.value) == (
        "The secret store 'Prod' refused to give 'db': Forbidden Caller is not authorized to perform action"
    )


def test_a_refusal_without_a_body_says_its_status(vault):
    vault(urllib.error.HTTPError("https://v", 502, "bad", None, io.BytesIO(b"<html>")))  # type: ignore[arg-type]
    with pytest.raises(CloudError, match="HTTP 502"):
        secret_stores.read_secret("Prod", {"vault": "prod"}, "tok", "db")


def test_a_vault_that_cannot_be_reached_is_retried(vault):
    vault(urllib.error.URLError("timed out"))
    with pytest.raises(CloudError, match="Could not reach the secret store 'Prod': timed out"):
        secret_stores.read_secret("Prod", {"vault": "prod"}, "tok", "db")


def test_no_failure_carries_the_token(vault):
    vault(urllib.error.URLError("refused Bearer tok-secret"))
    with pytest.raises(CloudError) as raised:
        secret_stores.read_secret("Prod", {"vault": "prod"}, "tok-secret-2", "db")
    assert "tok-secret-2" not in str(raised.value)
    assert raised.value.__cause__ is None


@pytest.mark.parametrize("answer", [{}, {"value": ""}, {"value": None}, {"value": 7}, []])
def test_a_secret_without_a_value_is_a_config_error(vault, answer):
    vault(answer)
    with pytest.raises(PipelineConfigError, match="has no value"):
        secret_stores.read_secret("Prod", {"vault": "prod"}, "tok", "db")


def test_a_name_that_is_not_a_secrets_never_reaches_the_vault(vault):
    opener = vault({"value": "x"})
    with pytest.raises(PipelineConfigError, match="is not a secret's name"):
        secret_stores.read_secret("Prod", {"vault": "prod"}, "tok", "../keys/k")
    assert opener.requests == []


# --- reading for a connection ---


def _store(session, tenant, **over) -> SecretStore:
    values = {
        "tenant_id": tenant.id,
        "name": "Prod",
        "type": "azure_key_vault",
        "settings": {"vault": "prod"},
        "sign_in": "host",
        "allowed_names": ["db-*"],
        "access_teams": [],
        **over,
    }
    row = SecretStore(**values)
    session.add(row)
    session.flush()
    return row


def _credential(session, tenant, fernet) -> CloudCredential:
    secret = Secret(tenant_id=tenant.id, name="cloud:prod", ciphertext=fernet.encrypt(b"client-secret"))
    session.add(secret)
    session.flush()
    row = CloudCredential(tenant_id=tenant.id, name="prod", provider="azure", settings=AZURE, secret_id=secret.id)
    session.add(row)
    session.flush()
    return row


def test_the_hosts_identity_signs_in_once_for_a_connect(session, tenant, vault, monkeypatch):
    store = _store(session, tenant, settings={"vault": "prod", "client_id": AZURE["client_id"]})
    asked = []
    monkeypatch.setattr(
        cloud, "host_azure_token", lambda scope, client_id=None: asked.append((scope, client_id)) or "t"
    )
    opener = vault({"value": "p@ss"})
    reader = secret_stores.Reader(session, None, tenant.id)
    assert reader.read(store.id, "db-user") == "p@ss"
    assert reader.read(store.id, "db-password") == "p@ss"
    assert asked == [("https://vault.azure.net/.default", AZURE["client_id"])]
    assert [r.get_header("Authorization") for r, _ in opener.requests] == ["Bearer t", "Bearer t"]


def test_a_cloud_credential_signs_in_with_its_own_secret(session, tenant, vault, monkeypatch):
    fernet = Fernet(Fernet.generate_key())
    credential = _credential(session, tenant, fernet)
    store = _store(session, tenant, sign_in="credential", cloud_credential_id=credential.id)
    asked = []
    monkeypatch.setattr(
        cloud, "azure_token", lambda settings, secret, scope: asked.append((settings, secret, scope)) or "t"
    )
    vault({"value": "p@ss"})
    reader = secret_stores.Reader(session, DbSecretResolver(session, fernet), tenant.id)
    assert reader.read(store.id, "db-password") == "p@ss"
    assert asked == [(AZURE, "client-secret", "https://vault.azure.net/.default")]


def test_a_name_the_store_no_longer_gives_out_is_a_config_error_before_any_sign_in(session, tenant, monkeypatch):
    store = _store(session, tenant, allowed_names=["crm-password"])
    monkeypatch.setattr(cloud, "host_azure_token", lambda *a, **k: pytest.fail("signed in"))
    with pytest.raises(PipelineConfigError, match="The secret store 'Prod' doesn't give out the secret 'db-password'"):
        secret_stores.Reader(session, None, tenant.id).read(store.id, "db-password")


def test_a_missing_store_and_another_organizations_read_the_same(session, tenant):
    other = Tenant(name="other")
    session.add(other)
    session.flush()
    theirs = _store(session, other)
    reader = secret_stores.Reader(session, None, tenant.id)
    for store_id in (uuid.uuid4(), theirs.id):
        with pytest.raises(PipelineConfigError) as raised:
            reader.read(store_id, "db-password")
        assert str(raised.value) == "The secret store a secret is read from no longer exists"


def test_a_store_whose_credential_is_gone_is_a_config_error(session, tenant):
    store = _store(session, tenant, sign_in="credential")
    with pytest.raises(PipelineConfigError, match="has no cloud credential to sign in with"):
        secret_stores.Reader(session, None, tenant.id).read(store.id, "db-password")


def test_only_a_secret_setting_is_read_from_a_store(session, tenant, vault, monkeypatch):
    store = _store(session, tenant)
    monkeypatch.setattr(cloud, "host_azure_token", lambda *a, **k: "t")
    opener = vault({"value": "p@ss"})
    named = secret_stores.ref(store.id, "db-password")
    out = resolve_config(
        {"host": named, "password": named},
        None,  # type: ignore[arg-type]
        config_schema=SCHEMA,
        tenant_id=tenant.id,
        stores=secret_stores.Reader(session, None, tenant.id),
    )
    assert out == {"host": named, "password": "p@ss"}
    assert len(opener.requests) == 1


def test_a_reference_is_never_passed_on_unread(tenant):
    named = secret_stores.ref(uuid.uuid4(), "db-password")
    with pytest.raises(PipelineConfigError, match="password names a secret in a secret store"):
        resolve_config({"password": named}, None, config_schema=SCHEMA, tenant_id=tenant.id)  # type: ignore[arg-type]
