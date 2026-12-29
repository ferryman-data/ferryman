import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from tests.api.conftest import login, new_user

from ferryman import cloud, secret_stores
from ferryman.api.security import hash_password
from ferryman.db.models.audit import AuditEvent
from ferryman.db.models.connection import Connection
from ferryman.db.models.secret import Secret
from ferryman.errors import CloudError, PipelineConfigError

AZURE = {"directory_id": "11111111-2222-3333-4444-555555555555", "client_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}
AWS = {"access_key_id": "AKIAIOSFODNN7EXAMPLE", "region": "eu-west-1"}
PG = {"host": "db.internal", "dbname": "app", "user": "ferryman"}


@pytest.fixture
def admin(new_client, user):
    c = new_client()
    login(c, user)
    return c


@pytest.fixture
def as_builder(new_client, api_engine, tenant, admin):
    # A role that may make and edit connections, which a Member may not.
    permissions = ["connections:view", "connections:create", "connections:update", "connections:test"]
    role = admin.post("/roles", json={"name": "builders", "permissions": permissions}).json()["id"]
    with Session(api_engine) as s:
        new_user(s, tenant_id=tenant.id, email="builder@b.com", password_hash=hash_password("pw"), role=role)
        s.commit()
    c = new_client()
    assert c.post("/auth/login", json={"email": "builder@b.com", "password": "pw"}).status_code == 200
    return c


@pytest.fixture
def builders_team(admin, as_builder):
    (builder,) = (u["id"] for u in admin.get("/users").json() if u["email"] == "builder@b.com")
    return admin.post("/teams", json={"name": "Builders", "member_ids": [builder]}).json()["id"]


def _store(client, **over):
    body = {
        "name": "Prod vault",
        "type": "azure_key_vault",
        "settings": {"vault": "prod-vault"},
        "sign_in": "host",
        "allowed_names": ["db-*"],
        **over,
    }
    return client.post("/secret-stores", json=body)


def _made(client, **over) -> dict:
    r = _store(client, **over)
    assert r.status_code == 201, r.text
    return r.json()


def _credential(client, provider="azure", **over) -> dict:
    body = {
        "name": f"{provider}-{uuid.uuid4().hex[:6]}",
        "provider": provider,
        "settings": AZURE if provider == "azure" else AWS,
        "secret": "cloud-secret",
        **over,
    }
    r = client.post("/cloud-credentials", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _named(store: dict, name: str = "db-password") -> str:
    return secret_stores.ref(uuid.UUID(store["id"]), name)


def _connection(client, password, config=PG, **over):
    body = {
        "name": f"pg-{uuid.uuid4().hex[:6]}",
        "roles": ["source"],
        "connector": "postgres",
        "config": {**config, "password": password},
        **over,
    }
    return client.post("/connections", json=body)


# --- the stores themselves ---


def test_secret_stores_need_a_login(client):
    assert client.get("/secret-stores").status_code == 401
    assert client.get("/connections/secret-stores").status_code == 401


def test_a_member_cannot_see_or_add_secret_stores(client, member):
    login(client, member)
    assert client.get("/secret-stores").status_code == 403
    assert _store(client).status_code == 403


def test_a_store_is_made_with_the_hosts_identity(admin, api_engine):
    body = _made(admin, settings={"vault": " Prod-Vault ", "client_id": AZURE["client_id"]})
    assert body["type"] == "azure_key_vault"
    assert body["settings"] == {"vault": "prod-vault", "client_id": AZURE["client_id"]}
    assert (body["sign_in"], body["cloud_credential"]) == ("host", None)
    assert body["allowed_names"] == ["db-*"]
    assert body["connections"] == []
    assert admin.get(f"/secret-stores/{body['id']}").json() == body
    assert admin.get("/secret-stores").json() == [body]
    with Session(api_engine) as s:
        event = s.scalar(sa.select(AuditEvent).where(AuditEvent.action == "secret_store.create"))
    assert (event.target_name, event.detail) == ("Prod vault", {"type": "azure_key_vault"})


def test_a_new_store_gives_out_nothing_and_is_for_admins_only(admin):
    made = admin.post(
        "/secret-stores",
        json={"name": "least", "type": "azure_key_vault", "settings": {"vault": "v-one"}, "sign_in": "host"},
    ).json()
    assert (made["allowed_names"], made["access_teams"]) == ([], [])


def test_a_store_signs_in_with_an_azure_cloud_credential(admin):
    credential = _credential(admin)
    body = _made(admin, sign_in="credential", cloud_credential_id=credential["id"])
    assert body["cloud_credential"] == {"id": credential["id"], "name": credential["name"], "provider": "azure"}


@pytest.mark.parametrize(
    ("over", "said"),
    [
        ({"sign_in": "credential"}, "Choose the cloud credential the store signs in with"),
        ({"sign_in": "credential", "cloud_credential_id": str(uuid.uuid4())}, "Unknown cloud credential"),
        ({"settings": {"vault": "no"}}, "vault must be the key vault's name"),
        ({"settings": {"vault": "prod", "endpoint": "https://evil.example"}}, "Not a setting"),
        ({"allowed_names": ["under_score"]}, "A name a store gives out"),
        ({"access_teams": ["nope"]}, "Unknown teams: nope"),
    ],
)
def test_a_store_that_is_refused(admin, over, said):
    r = _store(admin, **over)
    assert r.status_code == 400, r.text
    assert said in r.json()["detail"]


def test_the_hosts_identity_and_a_credential_are_refused_together(admin):
    r = _store(admin, cloud_credential_id=_credential(admin)["id"])
    assert (r.status_code, r.json()["detail"]) == (
        400,
        "A store signs in with the host's identity or a cloud credential, not both",
    )


def test_an_aws_credential_does_not_open_a_key_vault(admin):
    r = _store(admin, sign_in="credential", cloud_credential_id=_credential(admin, "aws")["id"])
    assert (r.status_code, r.json()["detail"]) == (400, "Azure Key Vault signs in with an Azure cloud credential")


def test_a_store_takes_a_credential_only_from_someone_who_may_use_it(admin, new_client, api_engine, tenant):
    credential = _credential(admin)
    permissions = ["secret_stores:view", "secret_stores:create", "secret_stores:update"]
    role = admin.post("/roles", json={"name": "vaults", "permissions": permissions}).json()["id"]
    with Session(api_engine) as s:
        new_user(s, tenant_id=tenant.id, email="vaults@b.com", password_hash=hash_password("pw"), role=role)
        s.commit()
    keeper = new_client()
    assert keeper.post("/auth/login", json={"email": "vaults@b.com", "password": "pw"}).status_code == 200
    r = _store(keeper, sign_in="credential", cloud_credential_id=credential["id"])
    assert (r.status_code, r.json()["detail"]) == (
        403,
        f"You don't have access to the cloud credential '{credential['name']}'",
    )
    mine = _made(keeper)
    r = keeper.patch(
        f"/secret-stores/{mine['id']}", json={"sign_in": "credential", "cloud_credential_id": credential["id"]}
    )
    assert r.status_code == 403
    # One an Admin gave the credential is still the keeper's to rename and to give to teams.
    theirs = _made(admin, name="theirs", sign_in="credential", cloud_credential_id=credential["id"])
    r = keeper.patch(f"/secret-stores/{theirs['id']}", json={"name": "renamed", "access_teams": None})
    assert r.status_code == 200, r.text
    assert r.json()["cloud_credential"]["id"] == credential["id"]
    # What the credential's sign-in reads is not: another vault, or more of this one's names,
    # with the credential sent back as it is or left out.
    same = {"sign_in": "credential", "cloud_credential_id": credential["id"]}
    for edit in (
        {"settings": {"vault": "another-vault"}},
        {"settings": {"vault": "another-vault"}, **same},
        {"allowed_names": ["*"]},
        {"allowed_names": ["*"], **same},
    ):
        r = keeper.patch(f"/secret-stores/{theirs['id']}", json=edit)
        assert (r.status_code, r.json()["detail"]) == (
            403,
            f"You don't have access to the cloud credential '{credential['name']}'",
        ), edit
    kept = admin.get(f"/secret-stores/{theirs['id']}").json()
    assert (kept["settings"], kept["allowed_names"]) == (theirs["settings"], theirs["allowed_names"])
    # Sent back unchanged, they ask for nothing.
    r = keeper.patch(
        f"/secret-stores/{theirs['id']}",
        json={"settings": theirs["settings"], "allowed_names": theirs["allowed_names"], **same},
    )
    assert r.status_code == 200, r.text


def test_a_name_is_the_organizations_to_give_once(admin):
    _made(admin)
    r = _store(admin)
    assert (r.status_code, r.json()["detail"]) == (409, "A secret store with that name already exists")
    # A rename too, whatever else the edit looks up before it is written.
    credential = _credential(admin)
    other = _made(admin, name="Other", sign_in="credential", cloud_credential_id=credential["id"])
    taken = _made(admin, name="Taken")["name"]
    for edit in ({"name": taken}, {"name": taken, "access_teams": None, "allowed_names": ["a-*"]}):
        r = admin.patch(f"/secret-stores/{other['id']}", json=edit)
        assert (r.status_code, r.json()["detail"]) == (409, "A secret store with that name already exists"), edit
    assert admin.get(f"/secret-stores/{other['id']}").json()["name"] == "Other"


def test_an_edit_changes_what_it_names(admin, api_engine):
    store = _made(admin)
    credential = _credential(admin)
    r = admin.patch(
        f"/secret-stores/{store['id']}",
        json={
            "name": "Vault two",
            "settings": {"vault": "vault-two"},
            "sign_in": "credential",
            "cloud_credential_id": credential["id"],
            "allowed_names": ["crm-password", "db-*"],
            "access_teams": None,
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["name"], body["settings"], body["sign_in"]) == ("Vault two", {"vault": "vault-two"}, "credential")
    assert body["cloud_credential"]["id"] == credential["id"]
    assert (body["allowed_names"], body["access_teams"]) == (["crm-password", "db-*"], None)
    back = admin.patch(f"/secret-stores/{store['id']}", json={"sign_in": "host"}).json()
    assert (back["sign_in"], back["cloud_credential"]) == ("host", None)
    with Session(api_engine) as s:
        event = s.scalar(sa.select(AuditEvent).where(AuditEvent.action == "secret_store.update"))
    assert event.detail == {
        "fields": ["access_teams", "allowed_names", "cloud_credential_id", "name", "settings", "sign_in"]
    }


def test_a_hosts_client_id_goes_when_the_store_takes_a_credential(admin):
    store = _made(admin, settings={"vault": "prod-vault", "client_id": AZURE["client_id"]})
    credential = _credential(admin)
    r = admin.patch(
        f"/secret-stores/{store['id']}", json={"sign_in": "credential", "cloud_credential_id": credential["id"]}
    )
    assert (r.status_code, "leave it out with a cloud credential" in r.text) == (400, True)
    r = admin.patch(
        f"/secret-stores/{store['id']}",
        json={"sign_in": "credential", "cloud_credential_id": credential["id"], "settings": {"vault": "prod-vault"}},
    )
    assert r.status_code == 200, r.text


def test_a_credential_a_store_signs_in_with_cannot_be_deleted(admin):
    credential = _credential(admin)
    store = _made(admin, sign_in="credential", cloud_credential_id=credential["id"])
    r = admin.delete(f"/cloud-credentials/{credential['id']}")
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "Used by secret stores: Prod vault. Give them another sign-in first.",
    )
    assert admin.delete(f"/secret-stores/{store['id']}").status_code == 204
    assert admin.delete(f"/cloud-credentials/{credential['id']}").status_code == 204


def test_a_team_a_store_is_restricted_to_cannot_be_deleted(admin):
    team = admin.post("/teams", json={"name": "Analysts"}).json()["id"]
    _made(admin, access_teams=[team])
    r = admin.delete(f"/teams/{team}")
    assert r.status_code == 409
    assert "secret store Prod vault" in r.json()["detail"]


def test_another_organizations_store_reads_as_missing(admin, api_engine):
    from ferryman.db.models.secret_store import SecretStore
    from ferryman.db.models.tenant import Tenant

    with Session(api_engine) as s:
        other = Tenant(name="other")
        s.add(other)
        s.flush()
        theirs = SecretStore(
            tenant_id=other.id,
            name="Theirs",
            type="azure_key_vault",
            settings={"vault": "theirs"},
            sign_in="host",
            allowed_names=["*"],
        )
        s.add(theirs)
        s.commit()
        theirs_id = str(theirs.id)
    assert admin.get("/secret-stores").json() == []
    assert admin.get(f"/secret-stores/{theirs_id}").status_code == 404
    assert admin.patch(f"/secret-stores/{theirs_id}", json={"name": "x"}).status_code == 404
    assert admin.delete(f"/secret-stores/{theirs_id}").status_code == 404
    r = _connection(admin, f"store:{uuid.UUID(theirs_id).hex}/db-password")
    assert (r.status_code, r.json()["detail"]) == (400, "password: unknown secret store")
    # Written where no secret is read from, it is only text, and names no store of theirs.
    r = _connection(admin, "pw", config={**PG, "user": f"store:{uuid.UUID(theirs_id).hex}/db-password"})
    assert r.status_code == 201, r.text
    for found in (r.json(), admin.get(f"/connections/{r.json()['id']}").json(), admin.get("/connections").json()[0]):
        assert [s["store_name"] for s in found["store_secrets"]] == [None]


# --- testing a store ---


def test_a_test_signs_in_and_reads_the_named_secret_without_returning_it(admin, monkeypatch):
    store = _made(admin, settings={"vault": "prod-vault", "client_id": AZURE["client_id"]})
    asked = []
    monkeypatch.setattr(
        cloud, "host_azure_token", lambda scope, client_id=None: asked.append((scope, client_id)) or "t"
    )
    monkeypatch.setattr(
        secret_stores,
        "read_secret",
        lambda name, settings, token, secret: asked.append((settings, token, secret)) or "v@lue",
    )
    r = admin.post(f"/secret-stores/{store['id']}/test", json={"secret_name": "db-password"})
    assert r.json() == {"ok": True, "read": "db-password", "error": None}
    assert "v@lue" not in r.text
    assert asked == [
        ("https://vault.azure.net/.default", AZURE["client_id"]),
        ({"vault": "prod-vault", "client_id": AZURE["client_id"]}, "t", "db-password"),
    ]


def test_a_test_without_a_name_only_signs_in(admin, monkeypatch):
    store = _made(admin)
    monkeypatch.setattr(cloud, "host_azure_token", lambda scope, client_id=None: "t")
    monkeypatch.setattr(secret_stores, "read_secret", lambda *a: pytest.fail("read a secret"))
    r = admin.post(f"/secret-stores/{store['id']}/test", json={})
    assert r.json() == {"ok": True, "read": None, "error": None}


def test_a_test_with_a_credential_signs_in_with_its_secret(admin, monkeypatch):
    credential = _credential(admin)
    store = _made(admin, sign_in="credential", cloud_credential_id=credential["id"])
    asked = []
    monkeypatch.setattr(
        cloud, "azure_token", lambda settings, secret, scope: asked.append((settings, secret, scope)) or "t"
    )
    assert admin.post(f"/secret-stores/{store['id']}/test", json={}).json()["ok"] is True
    assert asked == [(AZURE, "cloud-secret", "https://vault.azure.net/.default")]


def test_a_test_never_reads_a_name_the_store_does_not_give_out(admin, monkeypatch):
    store = _made(admin)
    monkeypatch.setattr(cloud, "host_azure_token", lambda *a, **k: pytest.fail("signed in"))
    r = admin.post(f"/secret-stores/{store['id']}/test", json={"secret_name": "crm-password"})
    assert r.json() == {"ok": False, "read": None, "error": "The store doesn't give out the secret 'crm-password'"}


@pytest.mark.parametrize(
    "failure",
    [CloudError("This host has no Azure identity to sign in with"), PipelineConfigError("has no secret named")],
)
def test_a_failed_test_says_why(admin, monkeypatch, failure):
    store = _made(admin)

    def refuse(*args, **kwargs):
        raise failure

    monkeypatch.setattr(cloud, "host_azure_token", refuse)
    r = admin.post(f"/secret-stores/{store['id']}/test", json={"secret_name": "db-password"})
    assert r.json() == {"ok": False, "read": None, "error": str(failure)}


# --- a connection's secret read from a store ---


def test_a_connection_names_a_secret_and_stores_no_value(admin, api_engine):
    store = _made(admin)
    r = _connection(admin, _named(store))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["config"]["password"] == _named(store)
    with Session(api_engine) as s:
        assert s.scalar(sa.select(sa.func.count()).select_from(Secret)) == 0
        assert s.get(Connection, uuid.UUID(body["id"])).config["password"] == _named(store)
    assert admin.get(f"/secret-stores/{store['id']}").json()["connections"] == [body["name"]]


def test_a_name_the_store_does_not_give_out_is_refused(admin):
    store = _made(admin)
    r = _connection(admin, _named(store, "crm-password"))
    assert (r.status_code, r.json()["detail"]) == (
        400,
        "password: the secret store 'Prod vault' doesn't give out the secret 'crm-password'",
    )


def test_a_reference_that_names_no_secret_is_refused_not_stored_as_a_password(admin, api_engine):
    from ferryman.db.models.secret import Secret

    store = _made(admin, allowed_names=["*"])
    for name in ("db_password", "", "a/b", "x" * 128):
        r = _connection(admin, f"store:{uuid.UUID(store['id']).hex}/{name}")
        assert (r.status_code, r.json()["detail"]) == (
            400,
            "password: a secret store's secret is named with letters, digits and hyphens only",
        ), name
    with Session(api_engine) as s:
        assert s.scalars(sa.select(Secret)).all() == []


def test_only_a_team_the_store_was_given_may_name_its_secrets(admin, as_builder, builders_team):
    closed = _made(admin)
    r = _connection(as_builder, _named(closed))
    assert (r.status_code, r.json()["detail"]) == (403, "You don't have access to the secret store 'Prod vault'")
    assert as_builder.get("/connections/secret-stores").json() == []
    admin.patch(f"/secret-stores/{closed['id']}", json={"access_teams": [builders_team]})
    assert as_builder.get("/connections/secret-stores").json() == [
        {"id": closed["id"], "name": "Prod vault", "type": "azure_key_vault", "allowed_names": ["db-*"]}
    ]
    assert _connection(as_builder, _named(closed)).status_code == 201


def test_repointing_a_connection_keeps_its_named_secret_only_for_those_the_store_was_given(
    admin, as_builder, builders_team
):
    store = _made(admin)
    made = _connection(admin, _named(store)).json()

    def edit(client, **config):
        body = {"name": made["name"], "config": {**PG, "password": _named(store), **config}}
        return client.patch(f"/connections/{made['id']}", json=body)

    # Renamed, it sends the secret nowhere new.
    r = as_builder.patch(f"/connections/{made['id']}", json={"name": "renamed", "config": made["config"]})
    assert r.status_code == 200, r.text
    made["name"] = "renamed"
    # Repointed, the secret would go to the host just typed.
    r = edit(as_builder, host="evil.example")
    assert (r.status_code, r.json()["detail"]) == (403, "You don't have access to the secret store 'Prod vault'")
    # Another of the store's secrets is as new a reference.
    r = as_builder.patch(
        f"/connections/{made['id']}",
        json={"name": "renamed", "config": {**PG, "password": _named(store, "db-admin")}},
    )
    assert r.status_code == 403
    admin.patch(f"/secret-stores/{store['id']}", json={"access_teams": [builders_team]})
    assert edit(as_builder, host="db2.internal").status_code == 200


def test_a_repoint_is_refused_once_the_store_stops_giving_the_name_out(admin):
    store = _made(admin)
    made = _connection(admin, _named(store)).json()
    admin.patch(f"/secret-stores/{store['id']}", json={"allowed_names": ["crm-*"]})
    body = {"name": made["name"], "config": {**PG, "host": "db2.internal", "password": _named(store)}}
    r = admin.patch(f"/connections/{made['id']}", json=body)
    assert (r.status_code, "doesn't give out the secret 'db-password'" in r.text) == (400, True)


def test_a_typed_password_replaced_by_a_named_secret_is_deleted(admin, api_engine):
    store = _made(admin)
    made = _connection(admin, "typed-password").json()
    with Session(api_engine) as s:
        assert s.scalar(sa.select(sa.func.count()).select_from(Secret)) == 1
    r = admin.patch(
        f"/connections/{made['id']}", json={"name": made["name"], "config": {**PG, "password": _named(store)}}
    )
    assert r.status_code == 200, r.text
    with Session(api_engine) as s:
        assert s.scalar(sa.select(sa.func.count()).select_from(Secret)) == 0
    # And back: the reference goes, and the typed value is stored.
    r = admin.patch(f"/connections/{made['id']}", json={"name": made["name"], "config": {**PG, "password": "typed"}})
    assert r.json()["config"]["password"].startswith("kv:")
    assert admin.get(f"/secret-stores/{store['id']}").json()["connections"] == []


def test_a_store_a_connection_reads_from_cannot_be_deleted(admin):
    store = _made(admin)
    made = _connection(admin, _named(store)).json()
    r = admin.delete(f"/secret-stores/{store['id']}")
    assert (r.status_code, r.json()["detail"]) == (
        409,
        f"Connections read a secret from it: {made['name']}. Give them another secret first.",
    )
    assert admin.delete(f"/connections/{made['id']}").status_code == 204
    assert admin.delete(f"/secret-stores/{store['id']}").status_code == 204


def test_who_may_not_see_connections_is_not_told_their_names(admin, new_client, api_engine, tenant):
    store = _made(admin)
    made = _connection(admin, _named(store)).json()
    permissions = ["secret_stores:view", "secret_stores:update", "secret_stores:delete"]
    role = admin.post("/roles", json={"name": "vaults", "permissions": permissions}).json()["id"]
    with Session(api_engine) as s:
        new_user(s, tenant_id=tenant.id, email="vaults@b.com", password_hash=hash_password("pw"), role=role)
        s.commit()
    c = new_client()
    assert c.post("/auth/login", json={"email": "vaults@b.com", "password": "pw"}).status_code == 200

    answers = [
        c.get("/secret-stores"),
        c.get(f"/secret-stores/{store['id']}"),
        c.patch(f"/secret-stores/{store['id']}", json={"name": "Vault"}),
        c.delete(f"/secret-stores/{store['id']}"),
    ]
    assert [r.status_code for r in answers] == [200, 200, 200, 409]
    assert not any(made["name"] in r.text for r in answers)
    assert admin.get(f"/secret-stores/{store['id']}").json()["connections"] == [made["name"]]


def test_a_check_reads_the_secret_and_connects_with_it(admin, monkeypatch):
    from ferryman.connectors.sources.postgres import PostgresSource

    store = _made(admin)
    monkeypatch.setattr(cloud, "host_azure_token", lambda scope, client_id=None: "t")
    monkeypatch.setattr(secret_stores, "read_secret", lambda name, settings, token, secret: f"value-of-{secret}")
    seen = []
    monkeypatch.setattr(PostgresSource, "connect", lambda self, config: seen.append(config["password"]))
    monkeypatch.setattr(PostgresSource, "close", lambda self: None)
    body = {"connector": "postgres", "roles": ["source"], "config": {**PG, "password": _named(store)}}
    r = admin.post("/connections/check", json=body)
    assert r.status_code == 200, r.text
    assert seen == ["value-of-db-password"]
    assert "value-of-db-password" not in r.text


def test_a_check_takes_no_lock_on_the_store_it_reads_from(admin, monkeypatch):
    # It signs in and reads the vault before its transaction ends: a slow vault would hold up
    # every save that names the store, and the store's own edit.
    from ferryman.connectors.sources.postgres import PostgresSource
    from ferryman.db.models.secret_store import SecretStore

    store = _made(admin)
    monkeypatch.setattr(cloud, "host_azure_token", lambda scope, client_id=None: "t")
    monkeypatch.setattr(secret_stores, "read_secret", lambda name, settings, token, secret: "v")
    monkeypatch.setattr(PostgresSource, "connect", lambda self, config: None)
    monkeypatch.setattr(PostgresSource, "close", lambda self: None)
    locked = []
    get = Session.get

    def recording(self, entity, ident, **kw):
        if entity is SecretStore:
            locked.append(bool(kw.get("with_for_update")))
        return get(self, entity, ident, **kw)

    monkeypatch.setattr(Session, "get", recording)
    config = {**PG, "password": _named(store)}
    r = admin.post("/connections/check", json={"connector": "postgres", "roles": ["source"], "config": config})
    assert r.status_code == 200, r.text
    # The check's own look and the read's: neither locks. A save's does.
    assert locked == [False, False]
    locked.clear()
    made = _connection(admin, _named(store)).json()
    assert locked == [True]
    locked.clear()
    edit = {"connection_id": made["id"], "config": {**config, "host": "elsewhere.internal"}}
    assert admin.post("/connections/check", json=edit).status_code == 200
    assert locked == [False, False]


def test_a_save_locks_the_stores_it_names_in_one_order(admin, monkeypatch):
    # Whichever setting names which: two saves naming the same two stores never wait on each other.
    from ferryman.db.models.secret_store import SecretStore

    one, two = sorted((_made(admin, name="One"), _made(admin, name="Two")), key=lambda s: uuid.UUID(s["id"]).hex)
    locked = []
    get = Session.get

    def recording(self, entity, ident, **kw):
        if entity is SecretStore and kw.get("with_for_update"):
            locked.append(str(ident))
        return get(self, entity, ident, **kw)

    monkeypatch.setattr(Session, "get", recording)
    config = {"account": "org-acct", "database": "DB", "warehouse": "WH", "user": "U"}
    for n, (key, passphrase) in enumerate(((one, two), (two, one))):
        body = {
            "name": f"sf-{n}",
            "connector": "snowflake",
            "roles": ["destination"],
            "config": {**config, "private_key": _named(key), "private_key_passphrase": _named(passphrase)},
        }
        r = admin.post("/connections", json=body)
        assert r.status_code == 201, r.text
    assert locked == [one["id"], two["id"]] * 2


def test_an_api_key_names_secrets_only_in_a_store_open_to_everyone(admin, new_client):
    store = _made(admin)
    key = admin.post(
        "/api-keys", json={"name": "files", "permissions": ["connections:view", "connections:create"]}
    ).json()["token"]
    bearer = new_client(csrf=False)
    bearer.headers["Authorization"] = f"Bearer {key}"
    assert _connection(bearer, _named(store)).status_code == 403
    admin.patch(f"/secret-stores/{store['id']}", json={"access_teams": None})
    assert _connection(bearer, _named(store)).status_code == 201
    assert bearer.get("/secret-stores").status_code == 403


def test_a_store_s_form_is_offered_only_azure_credentials(admin):
    azure = admin.post(
        "/cloud-credentials", json={"name": "az", "provider": "azure", "settings": AZURE, "secret": "s"}
    ).json()
    admin.post("/cloud-credentials", json={"name": "aws", "provider": "aws", "settings": AWS, "secret": "s"})

    assert admin.get("/secret-stores/cloud-credentials").json() == [
        {"id": azure["id"], "name": "az", "provider": "azure"}
    ]
