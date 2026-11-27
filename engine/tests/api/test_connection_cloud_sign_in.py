import uuid

import pytest
from sqlalchemy.orm import Session
from tests.api.conftest import login, new_user

from ferryman import cloud
from ferryman.api.security import hash_password
from ferryman.connectors.sources.postgres import PostgresSource
from ferryman.db.models.connection import Connection
from ferryman.db.models.secret import Secret
from ferryman.db.models.tenant import Tenant
from ferryman.errors import CloudError

AZURE = {"directory_id": "11111111-2222-3333-4444-555555555555", "client_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}
AWS = {"access_key_id": "AKIAIOSFODNN7EXAMPLE", "region": "eu-west-1"}
AZURE_CFG = {"host": "prod.postgres.database.azure.com", "dbname": "app", "user": "ferryman-app", "sslmode": "require"}
RDS_CFG = {"host": "prod.abc123.eu-west-1.rds.amazonaws.com", "dbname": "app", "user": "ferryman", "sslmode": "require"}


@pytest.fixture
def admin(new_client, user):
    c = new_client()
    login(c, user)
    return c


@pytest.fixture
def builders(admin):
    # A role that may make and edit connections, which a Member may not.
    r = admin.post(
        "/roles",
        json={
            "name": "builders",
            "permissions": ["connections:view", "connections:create", "connections:update"],
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.fixture
def as_builder(new_client, api_engine, tenant, builders):
    with Session(api_engine) as s:
        new_user(
            s,
            tenant_id=tenant.id,
            email="builder@b.com",
            password_hash=hash_password("pw"),
            role=builders,
        )
        s.commit()
    c = new_client()
    assert c.post("/auth/login", json={"email": "builder@b.com", "password": "pw"}).status_code == 200
    return c


@pytest.fixture
def builders_team(admin, as_builder):
    (builder,) = (u["id"] for u in admin.get("/users").json() if u["email"] == "builder@b.com")
    r = admin.post("/teams", json={"name": "Builders", "member_ids": [builder]})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _credential(admin, provider="azure", access_teams=None, name=None):
    body = {
        "name": name or f"{provider}-{uuid.uuid4().hex[:6]}",
        "provider": provider,
        "settings": AZURE if provider == "azure" else AWS,
        "secret": "cloud-secret",
    }
    if access_teams is not None:
        body["access_teams"] = access_teams
    r = admin.post("/cloud-credentials", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _create(client, credential_id, config=AZURE_CFG, role="source", **over):
    return client.post(
        "/connections",
        json={
            "name": f"{role}-{uuid.uuid4().hex[:6]}",
            "roles": [role],
            "connector": "postgres",
            "config": config,
            "cloud_credential_id": credential_id,
            **over,
        },
    )


# --- giving a connection a credential ---


def test_a_connection_signs_in_with_a_credential_instead_of_a_password(admin):
    cred = _credential(admin)
    r = _create(admin, cred["id"])
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["cloud_credential"] == {"id": cred["id"], "name": cred["name"], "provider": "azure"}
    assert "password" not in body["config"]
    assert admin.get(f"/connections/{body['id']}").json()["cloud_credential"]["id"] == cred["id"]
    listed = {c["id"]: c for c in admin.get("/connections").json()}
    assert listed[body["id"]]["cloud_credential"]["name"] == cred["name"]


def test_a_password_connection_has_no_credential(admin):
    r = admin.post(
        "/connections",
        json={
            "name": "pw",
            "roles": ["destination"],
            "connector": "postgres",
            "config": {"host": "h", "dbname": "d", "user": "u", "password": "p"},
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["cloud_credential"] is None


def test_a_password_and_a_credential_are_refused_together(admin):
    cred = _credential(admin)
    r = _create(admin, cred["id"], {**AZURE_CFG, "password": "p"})
    assert r.status_code == 400
    assert "password or a cloud credential, not both" in r.json()["detail"]


@pytest.mark.parametrize("sslmode", [None, "disable", "allow", "prefer"])
def test_the_token_never_goes_over_a_connection_that_may_be_unencrypted(admin, sslmode):
    cred = _credential(admin)
    config = {k: v for k, v in AZURE_CFG.items() if k != "sslmode"}
    if sslmode:
        config["sslmode"] = sslmode
    r = _create(admin, cred["id"], config)
    assert r.status_code == 400
    assert "set SSL mode to require, verify-ca or verify-full" in r.json()["detail"]


def test_an_azure_token_goes_only_to_azure_postgres_hosts(admin):
    cred = _credential(admin)
    r = _create(admin, cred["id"], {**AZURE_CFG, "host": "db.example.com"})
    assert r.status_code == 400
    assert ".postgres.database.azure.com" in r.json()["detail"]
    # An AWS token is signed for its host, so any host takes one.
    aws = _credential(admin, "aws")
    assert _create(admin, aws["id"], {**RDS_CFG, "host": "db.example.com"}).status_code == 201


def test_only_a_connector_that_can_sign_in_to_the_cloud_takes_a_credential(admin):
    cred = _credential(admin, "aws")
    r = admin.post(
        "/connections",
        json={
            "name": "sql",
            "roles": ["source"],
            "connector": "azuresql",
            "config": {"server": "x.database.windows.net", "database": "d"},
            "cloud_credential_id": cred["id"],
        },
    )
    assert r.status_code == 400
    assert "can't sign in with an AWS credential" in r.json()["detail"]


def test_an_unknown_or_another_organizations_credential_is_refused(admin, api_engine, fernet_key):
    assert _create(admin, str(uuid.uuid4())).status_code == 400
    from cryptography.fernet import Fernet

    from ferryman.db.models.cloud_credential import CloudCredential

    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.flush()
        secret = Secret(tenant_id=other.id, name="cloud:x", ciphertext=Fernet(fernet_key.encode()).encrypt(b"s"))
        s.add(secret)
        s.flush()
        theirs = CloudCredential(
            tenant_id=other.id,
            name="theirs",
            provider="azure",
            settings=AZURE,
            secret_id=secret.id,
            access_teams=None,
        )
        s.add(theirs)
        s.commit()
        theirs_id = str(theirs.id)
    r = _create(admin, theirs_id)
    assert r.status_code == 400
    assert r.json()["detail"] == "Unknown cloud credential"


# --- who may give one ---


def test_someone_may_give_only_a_credential_open_to_a_team_of_theirs(admin, as_builder, builders_team):
    admins_only = _credential(admin)
    for_builders = _credential(admin, access_teams=[builders_team])
    r = _create(as_builder, admins_only["id"])
    assert r.status_code == 403
    assert admins_only["name"] in r.json()["detail"]
    assert _create(as_builder, for_builders["id"]).status_code == 201
    usable = [c["id"] for c in as_builder.get("/connections/cloud-credentials").json()]
    assert usable == [for_builders["id"]]
    assert {c["id"] for c in admin.get("/connections/cloud-credentials").json()} == {
        admins_only["id"],
        for_builders["id"],
    }


def test_repointing_a_connection_with_a_credential_needs_the_credential(admin, as_builder):
    cred = _credential(admin)
    conn = _create(admin, cred["id"]).json()
    # A rename sends no token anywhere new.
    r = as_builder.patch(f"/connections/{conn['id']}", json={"name": "renamed", "config": AZURE_CFG})
    assert r.status_code == 200, r.text
    assert r.json()["cloud_credential"]["id"] == cred["id"]
    r = as_builder.patch(
        f"/connections/{conn['id']}",
        json={"name": "renamed", "config": {**AZURE_CFG, "host": "x.postgres.database.azure.com"}},
    )
    assert r.status_code == 403
    r = admin.patch(
        f"/connections/{conn['id']}",
        json={"name": "renamed", "config": {**AZURE_CFG, "host": "x.postgres.database.azure.com"}},
    )
    assert r.status_code == 200, r.text


def test_a_key_may_give_only_a_credential_open_to_everyone(admin, new_client, builders_team):
    closed = _credential(admin, access_teams=[builders_team])
    opened = _credential(admin)
    assert admin.patch(f"/cloud-credentials/{opened['id']}", json={"access_teams": None}).status_code == 200
    key = admin.post("/api-keys", json={"name": "k", "permissions": ["connections:view", "connections:create"]}).json()
    c = new_client()
    auth = {"Authorization": f"Bearer {key['token']}"}
    assert (
        c.post(
            "/connections",
            headers=auth,
            json={
                "name": "a",
                "roles": ["source"],
                "connector": "postgres",
                "config": AZURE_CFG,
                "cloud_credential_id": closed["id"],
            },
        ).status_code
        == 403
    )
    assert (
        c.post(
            "/connections",
            headers=auth,
            json={
                "name": "b",
                "roles": ["source"],
                "connector": "postgres",
                "config": AZURE_CFG,
                "cloud_credential_id": opened["id"],
            },
        ).status_code
        == 201
    )


# --- switching between a password and a credential ---


def test_switching_to_a_credential_deletes_the_stored_password(admin, api_engine):
    created = admin.post(
        "/connections",
        json={
            "name": "pw",
            "roles": ["source"],
            "connector": "postgres",
            "config": {**AZURE_CFG, "password": "p"},
        },
    ).json()
    ref = created["config"]["password"]
    cred = _credential(admin)
    # The SPA sends the stored ref back; with a credential it is dropped, not refused.
    r = admin.patch(
        f"/connections/{created['id']}",
        json={
            "name": "pw",
            "config": {**AZURE_CFG, "password": ref},
            "cloud_credential_id": cred["id"],
        },
    )
    assert r.status_code == 200, r.text
    assert "password" not in r.json()["config"]
    with Session(api_engine) as s:
        assert s.get(Secret, uuid.UUID(ref[len("kv:") :])) is None


def test_an_explicit_null_goes_back_to_a_password(admin):
    cred = _credential(admin)
    conn = _create(admin, cred["id"]).json()
    r = admin.patch(
        f"/connections/{conn['id']}",
        json={
            "name": conn["name"],
            "config": {**AZURE_CFG, "password": "p"},
            "cloud_credential_id": None,
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["cloud_credential"] is None
    assert r.json()["config"]["password"].startswith("kv:")


# --- deleting a credential in use ---


def test_a_credential_in_use_cannot_be_deleted(admin, api_engine):
    cred = _credential(admin)
    conn = _create(admin, cred["id"], name="orders-db").json()
    r = admin.delete(f"/cloud-credentials/{cred['id']}")
    assert r.status_code == 409
    assert "orders-db" in r.json()["detail"]
    assert (
        admin.patch(
            f"/connections/{conn['id']}",
            json={
                "name": "orders-db",
                "config": AZURE_CFG,
                "cloud_credential_id": None,
            },
        ).status_code
        == 200
    )
    assert admin.delete(f"/cloud-credentials/{cred['id']}").status_code == 204
    with Session(api_engine) as s:
        assert s.get(Connection, uuid.UUID(conn["id"])).cloud_credential_id is None


# --- connecting ---


def test_test_connects_with_a_token_from_the_cloud_as_the_password(admin, monkeypatch):
    cred = _credential(admin)
    conn = _create(admin, cred["id"]).json()
    asked, connected = [], []
    monkeypatch.setattr(
        cloud,
        "azure_token",
        lambda settings, secret, scope: asked.append((settings, secret, scope)) or "the-token",
    )
    monkeypatch.setattr(
        PostgresSource,
        "connect",
        lambda self, config: connected.append((config, self.cloud_token)),
    )
    monkeypatch.setattr(PostgresSource, "close", lambda self: None)
    # Its connect is stood in for, so there is no database to ask what the user may do (#288).
    monkeypatch.setattr(PostgresSource, "access_checks", lambda self: [])
    r = admin.post(f"/connections/{conn['id']}/test")
    assert (r.json()["ok"], r.json()["error"]) == (True, None)
    assert asked == [(AZURE, "cloud-secret", cloud.AZURE_POSTGRES_SCOPE)]
    config, token = connected[0]
    # On the connector, never in the config.
    assert token == "the-token"
    assert "password" not in config
    assert config["user"] == "ferryman-app"


def test_a_cloud_refusal_is_the_test_s_answer(admin, monkeypatch):
    cred = _credential(admin)
    conn = _create(admin, cred["id"]).json()

    def refuse(*args):
        raise CloudError("Microsoft Entra refused the sign-in: AADSTS7000215: Invalid client secret provided.")

    monkeypatch.setattr(cloud, "azure_token", refuse)
    r = admin.post(f"/connections/{conn['id']}/test").json()
    refusal = "Microsoft Entra refused the sign-in: AADSTS7000215: Invalid client secret provided."
    assert (r["ok"], r["error"]) == (False, refusal)
    # And as the one check it got to (#288).
    assert [(c["check"], c["outcome"], c["detail"]) for c in r["checks"]] == [("Connects", "failed", refusal)]


# --- Azure SQL ---

SQL_CFG = {"server": "prod.database.windows.net", "database": "app"}


def _sql(client, credential_id, config=SQL_CFG):
    return client.post(
        "/connections",
        json={
            "name": f"sql-{uuid.uuid4().hex[:6]}",
            "roles": ["source"],
            "connector": "azuresql",
            "config": config,
            "cloud_credential_id": credential_id,
        },
    )


def test_an_azure_sql_connection_signs_in_with_an_azure_credential_and_no_user(admin):
    cred = _credential(admin)
    r = _sql(admin, cred["id"])
    assert r.status_code == 201, r.text
    assert r.json()["cloud_credential"]["provider"] == "azure"
    assert "user" not in r.json()["config"]


def test_with_a_credential_azure_sql_takes_no_user(admin):
    cred = _credential(admin)
    r = _sql(admin, cred["id"], {**SQL_CFG, "user": "sa"})
    assert r.status_code == 400
    assert r.json()["detail"].endswith("leave out user")


def test_with_a_password_azure_sql_still_needs_a_user(admin):
    r = _sql(admin, None, {**SQL_CFG, "password": "p"})
    assert r.status_code == 400
    assert r.json()["detail"] == "user is required to sign in with a password"
    assert _sql(admin, None, {**SQL_CFG, "user": "sa", "password": "p"}).status_code == 201


@pytest.mark.parametrize(
    "config, problem",
    [
        ({**SQL_CFG, "server": "sql.example.com"}, "the server must end in .database.windows.net"),
        ({**SQL_CFG, "encrypt": "no"}, "set Encrypt to yes and Trust server certificate to no"),
        ({**SQL_CFG, "trust_server_certificate": "yes"}, "set Encrypt to yes and Trust server certificate to no"),
    ],
)
def test_an_azure_sql_token_goes_only_encrypted_to_a_checked_azure_server(admin, config, problem):
    cred = _credential(admin)
    r = _sql(admin, cred["id"], config)
    assert r.status_code == 400
    assert problem in r.json()["detail"]
