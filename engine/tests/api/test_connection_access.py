import uuid
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from tests.api.conftest import login

from ferryman.api.security import hash_password
from ferryman.db.models.audit import AuditEvent
from ferryman.db.models.user import User

CFG = {"host": "h", "dbname": "d", "user": "u", "password": "p"}


def _connection(client, role="source", access_roles=..., name=None):
    # A destination in another database, so a pipeline never writes the table it reads.
    config = CFG if role == "source" else {**CFG, "dbname": "dw"}
    body = {
        "name": name or f"{role}-{uuid.uuid4().hex[:6]}",
        "roles": [role],
        "connector": "postgres",
        "config": config,
    }
    if access_roles is not ...:
        body["access_roles"] = access_roles
    r = client.post("/connections", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _pipeline(client, src, dst, name="p1"):
    r = client.post(
        "/pipelines",
        json={
            "name": name,
            "source_connection_id": src,
            "destination_connection_id": dst,
            "stream": "orders",
            "read_strategy": "FULL_LOAD",
            "write_mode": "MERGE",
            "delete_strategy": "IGNORE",
            "primary_key_columns": ["id"],
            "schedule_type": "MANUAL",
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


def _user_with_role(api_engine, tenant_id, role: str, email: str):
    with Session(api_engine) as s:
        s.add(User(id=uuid.uuid4(), tenant_id=tenant_id, email=email, password_hash=hash_password("pw"), role=role))
        s.commit()
    return SimpleNamespace(email=email, password="pw")


@pytest.fixture
def admin(new_client, user):
    c = new_client()
    login(c, user)
    return c


@pytest.fixture
def as_member(new_client, member):
    c = new_client()
    login(c, member)
    return c


# --- what restricting does ---


def test_an_unrestricted_connection_is_usable_by_every_member(admin, as_member):
    conn = _connection(admin)
    assert conn["access_roles"] is None
    assert [c["usable"] for c in as_member.get("/connections").json()] == [True]
    assert _not_refused(as_member.get(f"/connections/{conn['id']}/streams"))


def _not_refused(response) -> bool:
    # The host doesn't resolve, so the call fails, but not for access.
    return response.status_code != 403


ROUTES = [
    ("GET", "/connections/{id}/streams", None),
    ("GET", "/connections/{id}/stream-folders", None),
    ("GET", "/connections/{id}/namespaces", None),
    ("GET", "/connections/{id}/streams/orders/schema", None),
    ("GET", "/connections/{id}/table?namespace=public&name=orders", None),
]


@pytest.mark.parametrize("method, path, body", ROUTES)
def test_a_connection_for_admins_only_refuses_a_member_everywhere_its_credentials_go(
    admin, as_member, method, path, body
):
    conn = _connection(admin, access_roles=[])
    r = as_member.request(method, path.format(id=conn["id"]), json=body)
    assert r.status_code == 403
    assert "don't have access" in r.json()["detail"]


# --- a role is a grant of what is restricted to it (#265) ---


def _role(admin, name, permissions):
    r = admin.post("/roles", json={"name": name, "permissions": permissions})
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.fixture
def helpdesk(admin, new_client, api_engine, tenant):
    # Finance may use connections; Helpdesk holds all of that and manages users besides, so by
    # permissions alone Finance is a role Helpdesk may hand out.
    use = ["connections:view", "connections:use", "connections:test"]
    finance = _role(admin, "finance", use)
    desk = _role(
        admin,
        "helpdesk",
        [
            *use,
            "users:view",
            "users:create",
            "users:update",
            "users:set_role",
            "users:delete",
            "roles:view",
        ],
    )
    client = new_client()
    login(client, _user_with_role(api_engine, tenant.id, desk, "desk@b.com"))
    teller = _user_with_role(api_engine, tenant.id, finance, "teller@b.com")
    other = _user_with_role(api_engine, tenant.id, desk, "other@b.com")
    ids = {u["email"]: u["id"] for u in admin.get("/users").json()}
    return SimpleNamespace(
        client=client,
        finance=finance,
        desk=desk,
        teller=ids[teller.email],
        other=ids[other.email],
    )


REACH = "That role can use connections or cloud credentials your role has no access to"


def test_nobody_puts_a_user_in_a_role_that_uses_a_connection_they_cant(admin, helpdesk):
    conn = _connection(admin, access_roles=[helpdesk.finance])
    assert helpdesk.client.post(f"/connections/{conn['id']}/test").status_code == 403

    made = helpdesk.client.post(
        "/users", json={"email": "new@b.com", "password": "password123", "role": helpdesk.finance}
    )
    moved = helpdesk.client.put(f"/users/{helpdesk.other}/role", json={"role": helpdesk.finance})

    assert (made.status_code, made.json()["detail"]) == (403, REACH)
    assert (moved.status_code, moved.json()["detail"]) == (403, REACH)
    assert "new@b.com" not in [u["email"] for u in admin.get("/users").json()]


def test_nobody_takes_over_an_account_whose_role_uses_a_connection_they_cant(admin, helpdesk):
    _connection(admin, access_roles=[helpdesk.finance])

    reset = helpdesk.client.patch(f"/users/{helpdesk.teller}", json={"password": "password456"})
    removed = helpdesk.client.delete(f"/users/{helpdesk.teller}")

    assert (reset.status_code, reset.json()["detail"]) == (403, REACH)
    assert removed.status_code == 403


def test_a_role_restricted_to_nothing_more_can_still_be_given(admin, helpdesk):
    # Open to both roles, or to the actor's own as well: nothing the actor couldn't already use.
    _connection(admin)
    _connection(admin, access_roles=[helpdesk.finance, helpdesk.desk])

    made = helpdesk.client.post(
        "/users", json={"email": "new@b.com", "password": "password123", "role": helpdesk.finance}
    )
    reset = helpdesk.client.patch(f"/users/{helpdesk.teller}", json={"password": "password456"})

    assert (made.status_code, reset.status_code) == (201, 200)


def test_a_role_that_uses_a_cloud_credential_they_cant_is_refused_too(admin, helpdesk):
    made = admin.post(
        "/cloud-credentials",
        json={
            "name": "lake",
            "provider": "azure",
            "access_roles": [helpdesk.finance],
            "settings": {
                "directory_id": "11111111-2222-3333-4444-555555555555",
                "client_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            },
            "secret": "s3cret-value",
        },
    )
    assert made.status_code == 201, made.text

    r = helpdesk.client.post("/users", json={"email": "new@b.com", "password": "password123", "role": helpdesk.finance})

    assert (r.status_code, r.json()["detail"]) == (403, REACH)


def test_an_admin_gives_any_role(admin, helpdesk):
    _connection(admin, access_roles=[helpdesk.finance])
    r = admin.post("/users", json={"email": "new@b.com", "password": "password123", "role": helpdesk.finance})
    assert r.status_code == 201, r.text


def test_testing_a_connection_is_gated_too(admin, new_client, api_engine, tenant):
    role = admin.post("/roles", json={"name": "testers", "permissions": ["connections:view", "connections:test"]})
    assert role.status_code == 201, role.text
    tester = new_client()
    login(tester, _user_with_role(api_engine, tenant.id, role.json()["id"], "tester@b.com"))
    conn = _connection(admin, access_roles=[])
    assert tester.post(f"/connections/{conn['id']}/test").status_code == 403


def test_a_member_still_sees_a_restricted_connection_marked_unusable(admin, as_member):
    conn = _connection(admin, access_roles=[])
    listed = as_member.get("/connections").json()
    assert [(c["id"], c["usable"]) for c in listed] == [(conn["id"], False)]
    assert admin.get("/connections").json()[0]["usable"] is True


def test_a_member_can_neither_edit_nor_delete_a_connection_they_cannot_use(new_client, admin, api_engine, tenant):
    # A member with connections:update and :delete (a custom role) but not on the list.
    role = admin.post(
        "/roles",
        json={
            "name": "editors",
            "permissions": ["connections:view", "connections:use", "connections:update", "connections:delete"],
        },
    )
    assert role.status_code == 201, role.text
    editor = new_client()
    login(editor, _user_with_role(api_engine, tenant.id, role.json()["id"], "editor@b.com"))
    conn = _connection(admin, access_roles=["MEMBER"])
    assert editor.patch(f"/connections/{conn['id']}", json={"name": "x", "config": CFG}).status_code == 403
    assert editor.delete(f"/connections/{conn['id']}").status_code == 403
    # Listed by its role, the same user can.
    admin.patch(
        f"/connections/{conn['id']}", json={"name": conn["name"], "config": CFG, "access_roles": [role.json()["id"]]}
    )
    assert editor.patch(f"/connections/{conn['id']}", json={"name": "renamed", "config": CFG}).status_code == 200


def test_listing_the_member_role_lets_members_use_it(admin, as_member):
    conn = _connection(admin, access_roles=["MEMBER"])
    assert as_member.get("/connections").json()[0]["usable"] is True
    assert _not_refused(as_member.get(f"/connections/{conn['id']}/streams"))


# --- setting it ---


def test_only_known_roles_can_be_listed_and_admin_needs_no_listing(admin):
    body = {"name": "s", "roles": ["source"], "connector": "postgres", "config": CFG}
    assert admin.post("/connections", json={**body, "access_roles": ["nope"]}).status_code == 400
    r = admin.post("/connections", json={**body, "access_roles": ["ADMIN"]})
    assert (r.status_code, "Admin always has access" in r.json()["detail"]) == (400, True)


def test_a_stored_role_that_no_longer_exists_is_dropped_when_sent_back(admin, api_engine):
    # #266: a role deleted while a connection named it left its id in the list. The form sends
    # the stored list back with no box to untick it, and every save was a 400 until the
    # connection was opened to everyone.
    from ferryman.db.models.connection import Connection

    gone = str(uuid.uuid4())
    conn = _connection(admin, access_roles=["MEMBER"])
    with Session(api_engine) as s:
        s.get(Connection, uuid.UUID(conn["id"])).access_roles = [gone, "MEMBER"]
        s.commit()

    saved = admin.patch(
        f"/connections/{conn['id']}", json={"name": conn["name"], "config": CFG, "access_roles": [gone, "MEMBER"]}
    )

    assert (saved.status_code, saved.json()["access_roles"]) == (200, ["MEMBER"])
    # Only what was stored: an id never there is still refused, and so is the gone one from now on.
    for unknown in (str(uuid.uuid4()), gone):
        r = admin.patch(
            f"/connections/{conn['id']}", json={"name": conn["name"], "config": CFG, "access_roles": [unknown]}
        )
        assert (r.status_code, r.json()["detail"]) == (400, f"Unknown roles: {unknown}")


def test_an_update_keeps_the_list_unless_it_is_sent_and_null_opens_it(admin):
    conn = _connection(admin, access_roles=[])
    kept = admin.patch(f"/connections/{conn['id']}", json={"name": "renamed", "config": CFG}).json()
    assert kept["access_roles"] == []
    opened = admin.patch(
        f"/connections/{conn['id']}", json={"name": "renamed", "config": CFG, "access_roles": None}
    ).json()
    assert opened["access_roles"] is None


def test_the_role_options_are_member_and_the_custom_roles(admin):
    admin.post("/roles", json={"name": "analysts", "permissions": ["connections:view"]})
    names = [o["name"] for o in admin.get("/connections/access-roles").json()]
    assert names == ["Member", "analysts"]


def test_changing_access_is_audited_by_field_name(admin, api_engine):
    conn = _connection(admin)
    admin.patch(f"/connections/{conn['id']}", json={"name": conn["name"], "config": CFG, "access_roles": []})
    with Session(api_engine) as s:
        event = s.scalars(sa.select(AuditEvent).filter_by(action="connection.update")).one()
    assert "access_roles" in event.detail["fields"]


# --- pipelines on a restricted connection ---


def test_a_member_cannot_build_a_pipeline_on_a_connection_they_cannot_use(admin, as_member):
    src = _connection(admin, access_roles=[])
    dst = _connection(admin, role="destination")
    body = {
        "name": "p",
        "source_connection_id": src["id"],
        "destination_connection_id": dst["id"],
        "stream": "orders",
        "read_strategy": "FULL_LOAD",
        "write_mode": "MERGE",
        "delete_strategy": "IGNORE",
        "primary_key_columns": ["id"],
        "schedule_type": "MANUAL",
    }
    assert as_member.post("/pipelines", json=body).status_code == 403
    assert as_member.post("/pipelines/validate", json=body).status_code == 403


def test_a_member_runs_and_renames_but_cannot_rebehave_a_pipeline_on_a_restricted_connection(admin, as_member):
    # Operating a pipeline does only what was configured; a behavior edit re-reads the source.
    src = _connection(admin, access_roles=[])
    dst = _connection(admin, role="destination")
    p = _pipeline(admin, src["id"], dst["id"])
    assert as_member.post(f"/pipelines/{p['id']}/runs").status_code == 201
    assert as_member.patch(f"/pipelines/{p['id']}", json={"name": "renamed"}).status_code == 200
    r = as_member.patch(f"/pipelines/{p['id']}", json={"primary_key_columns": ["id", "region"]})
    assert r.status_code == 403


def test_dropping_the_destination_table_needs_the_destination(new_client, admin, api_engine, tenant):
    role = admin.post(
        "/roles",
        json={
            "name": "cleaners",
            "permissions": [
                "pipelines:view",
                "pipelines:delete",
                "runs:view",
                "connections:view",
            ],
        },
    ).json()
    cleaner = new_client()
    login(cleaner, _user_with_role(api_engine, tenant.id, role["id"], "cleaner@b.com"))
    src = _connection(admin)
    dst = _connection(admin, role="destination", access_roles=[])
    p = _pipeline(admin, src["id"], dst["id"])
    r = cleaner.delete(f"/pipelines/{p['id']}?drop_destination_table=true")
    assert r.status_code == 403


def test_an_unknown_connection_in_a_pipeline_is_still_a_400(admin):
    dst = _connection(admin, role="destination")
    r = admin.post(
        "/pipelines",
        json={
            "name": "p",
            "source_connection_id": str(uuid.uuid4()),
            "destination_connection_id": dst["id"],
            "stream": "orders",
            "read_strategy": "FULL_LOAD",
            "write_mode": "MERGE",
            "delete_strategy": "IGNORE",
            "primary_key_columns": ["id"],
            "schedule_type": "MANUAL",
        },
    )
    assert r.status_code == 400


# --- API keys ---


def _key(admin, connection_ids=(), permissions=("connections:view", "connections:test")):
    r = admin.post(
        "/api-keys",
        json={
            "name": f"k-{uuid.uuid4().hex[:6]}",
            "permissions": list(permissions),
            "connection_ids": list(connection_ids),
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_a_key_uses_a_restricted_connection_only_if_it_lists_it(admin, new_client):
    restricted = _connection(admin, access_roles=["MEMBER"])
    open_ = _connection(admin)
    unlisted = _key(admin)
    listed = _key(admin, [restricted["id"]])
    assert listed["connection_ids"] == [restricted["id"]]
    c = new_client()
    for token, want in ((unlisted["token"], 403), (listed["token"], 200)):
        r = c.post(f"/connections/{restricted['id']}/test", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == want
    r = c.post(f"/connections/{open_['id']}/test", headers={"Authorization": f"Bearer {unlisted['token']}"})
    assert r.status_code == 200


def test_a_key_lists_only_connections_its_maker_can_use(admin, new_client, api_engine, tenant):
    role = admin.post(
        "/roles",
        json={
            "name": "keymakers",
            "permissions": [
                "api_keys:view",
                "api_keys:create",
                "connections:view",
                "connections:use",
            ],
        },
    )
    assert role.status_code == 201, role.text
    maker = new_client()
    login(maker, _user_with_role(api_engine, tenant.id, role.json()["id"], "maker@b.com"))
    secret = _connection(admin, access_roles=[])
    r = maker.post(
        "/api-keys", json={"name": "k", "permissions": ["connections:view"], "connection_ids": [secret["id"]]}
    )
    assert r.status_code == 403
    r = maker.post(
        "/api-keys", json={"name": "k", "permissions": ["connections:view"], "connection_ids": [str(uuid.uuid4())]}
    )
    assert r.status_code == 400


def test_rotating_a_key_drops_a_connection_deleted_since(admin):
    conn = _connection(admin, access_roles=["MEMBER"])
    key = _key(admin, [conn["id"]])
    assert admin.delete(f"/connections/{conn['id']}").status_code == 204
    rotated = admin.post(f"/api-keys/{key['id']}/rotate", json={})
    assert (rotated.status_code, rotated.json()["connection_ids"]) == (200, [])


def test_a_change_that_restarts_pipelines_needs_pipelines_update(admin, new_client, api_engine, tenant):
    # Moving a connection restarts its pipelines from the beginning (#130), a pipeline change.
    role = admin.post(
        "/roles",
        json={
            "name": "Connection editors",
            "permissions": ["connections:view", "connections:use", "connections:update"],
        },
    ).json()
    editor = new_client()
    login(editor, _user_with_role(api_engine, tenant.id, role["id"], "ed@x.com"))
    src, dst = _connection(admin), _connection(admin, role="destination")
    _pipeline(admin, src["id"], dst["id"])
    r = admin.post(
        "/pipelines",
        json={
            "name": "inc",
            "source_connection_id": src["id"],
            "destination_connection_id": dst["id"],
            "stream": "people",
            "read_strategy": "INCREMENTAL",
            "read_config": {"cursor_column": "updated_at"},
            "write_mode": "MERGE",
            "delete_strategy": "IGNORE",
            "primary_key_columns": ["id"],
            "schedule_type": "MANUAL",
        },
    )
    assert r.status_code == 201, r.text

    moved = editor.patch(
        f"/connections/{dst['id']}",
        json={
            "name": dst["name"],
            "config": {**dst["config"], "password": "p", "host": "elsewhere"},
        },
    )
    renamed = editor.patch(f"/connections/{dst['id']}", json={"name": "renamed", "config": dst["config"]})

    assert (moved.status_code, moved.json()["detail"]) == (
        403,
        "Missing permission: pipelines:update. This change restarts pipelines from the beginning: inc",
    )
    assert renamed.status_code == 200, renamed.text


_KEY_BODY = {"name": "made-by-key", "roles": ["source"], "connector": "postgres", "config": CFG}
_MAKES = ("connections:view", "connections:create", "connections:update", "connections:use")


def _as_key(new_client, key):
    client = new_client(csrf=False)
    client.headers["Authorization"] = f"Bearer {key['token']}"
    return client


def test_a_key_may_use_the_restricted_connection_it_creates(admin, new_client):
    # #425: files applied with a key make connections restricted to roles, and the key that made
    # one was then refused its every use. It gave the credentials itself: it gains nothing.
    maker = _key(admin, permissions=_MAKES)
    made = _as_key(new_client, maker).post("/connections", json={**_KEY_BODY, "access_roles": ["MEMBER"]})
    assert (made.status_code, made.json()["usable"]) == (201, True)
    conn = made.json()["id"]
    assert _as_key(new_client, maker).post(f"/connections/{conn}/pause").status_code == 200
    listed = {k["id"]: k["connection_ids"] for k in admin.get("/api-keys").json()}
    assert listed[maker["id"]] == [conn]

    other = _key(admin, permissions=_MAKES)
    assert _as_key(new_client, other).post(f"/connections/{conn}/pause").status_code == 403
    assert {k["id"]: k["connection_ids"] for k in admin.get("/api-keys").json()}[other["id"]] == []


def test_a_key_that_creates_an_open_connection_is_given_nothing(admin, new_client):
    maker = _key(admin, permissions=_MAKES)
    assert _as_key(new_client, maker).post("/connections", json=_KEY_BODY).status_code == 201
    assert admin.get("/api-keys").json()[0]["connection_ids"] == []


def test_a_key_that_restricts_a_connection_it_uses_keeps_the_use_of_it(admin, new_client):
    # Open, it was the key's to use; closing it to some roles takes nothing from the key.
    open_ = _connection(admin)
    maker = _key(admin, permissions=_MAKES)
    key = _as_key(new_client, maker)
    stored = key.get(f"/connections/{open_['id']}").json()
    edited = key.patch(
        f"/connections/{open_['id']}", json={"name": stored["name"], "config": stored["config"], "access_roles": []}
    )
    assert (edited.status_code, edited.json()["usable"]) == (200, True)
    assert key.post(f"/connections/{open_['id']}/pause").status_code == 200


def test_a_dry_run_gives_a_key_nothing(admin, new_client):
    open_ = _connection(admin)
    maker = _key(admin, permissions=_MAKES)
    key = _as_key(new_client, maker)
    stored = key.get(f"/connections/{open_['id']}").json()
    body = {"name": stored["name"], "config": stored["config"], "access_roles": []}
    assert key.patch(f"/connections/{open_['id']}?dry_run=true", json=body).status_code == 200
    assert admin.get("/api-keys").json()[0]["connection_ids"] == []


def test_a_key_gains_no_connection_it_could_not_use_by_editing_it(admin, new_client):
    closed = _connection(admin, access_roles=[])
    maker = _key(admin, permissions=_MAKES)
    key = _as_key(new_client, maker)
    stored = admin.get(f"/connections/{closed['id']}").json()
    body = {"name": stored["name"], "config": stored["config"], "access_roles": ["MEMBER"]}
    assert key.patch(f"/connections/{closed['id']}", json=body).status_code == 403
    assert admin.get("/api-keys").json()[0]["connection_ids"] == []


def test_a_key_that_creates_a_restricted_connection_under_a_taken_name_is_told_so(admin, new_client):
    _connection(admin, name="made-by-key")
    maker = _key(admin, permissions=_MAKES)
    again = _as_key(new_client, maker).post("/connections", json={**_KEY_BODY, "access_roles": []})
    assert (again.status_code, again.json()["detail"]) == (409, "A connection named made-by-key already exists")


def test_a_deleted_connection_leaves_no_key_s_list(admin, new_client):
    maker = _key(admin, permissions=(*_MAKES, "connections:delete"))
    key = _as_key(new_client, maker)
    made = key.post("/connections", json={**_KEY_BODY, "access_roles": []}).json()
    assert key.delete(f"/connections/{made['id']}").status_code == 204
    assert admin.get("/api-keys").json()[0]["connection_ids"] == []


def test_rotating_a_key_drops_a_connection_its_new_maker_cannot_use(admin, new_client, api_engine, tenant):
    # A key that restricts an open connection to admins keeps the use of it, which its maker
    # then has not. Rotating must not be refused for that: the connection leaves the list.
    grants = [*_MAKES, "api_keys:view", "api_keys:create"]
    role = _role(admin, "builders", grants)
    builder = _user_with_role(api_engine, tenant.id, role, "builder@b.com")
    session = new_client()
    login(session, builder)
    open_ = _connection(admin)
    made = session.post("/api-keys", json={"name": "theirs", "permissions": list(_MAKES)})
    assert made.status_code == 201, made.text
    key = _as_key(new_client, made.json())
    stored = key.get(f"/connections/{open_['id']}").json()
    body = {"name": stored["name"], "config": stored["config"], "access_roles": []}
    assert key.patch(f"/connections/{open_['id']}", json=body).status_code == 200

    rotated = session.post(f"/api-keys/{made.json()['id']}/rotate", json={})
    assert (rotated.status_code, rotated.json()["connection_ids"]) == (200, [])
