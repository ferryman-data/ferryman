import uuid
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.orm import Session
from tests.api.conftest import login, new_user

from ferryman.api import connections as connections_service
from ferryman.api.principal import Principal
from ferryman.api.security import hash_password
from ferryman.db.models.audit import AuditEvent

CFG = {"host": "h", "dbname": "d", "user": "u", "password": "p"}


def _connection(client, role="source", access_teams=..., name=None):
    # A destination in another database, so a pipeline never writes the table it reads.
    config = CFG if role == "source" else {**CFG, "dbname": "dw"}
    body = {
        "name": name or f"{role}-{uuid.uuid4().hex[:6]}",
        "roles": [role],
        "connector": "postgres",
        "config": config,
    }
    if access_teams is not ...:
        body["access_teams"] = access_teams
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
        new_user(s, tenant_id=tenant_id, email=email, password_hash=hash_password("pw"), role=role)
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
    assert conn["access_teams"] is None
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


def test_access_roles_is_refused_not_ignored(admin):
    # Ignored, a body that asked for admins only would save a connection everyone can use.
    body = {"name": "old-client", "roles": ["source"], "connector": "postgres", "config": CFG, "access_roles": []}
    assert admin.post("/connections", json=body).status_code == 422
    conn = _connection(admin, access_teams=[])
    edit = {"name": conn["name"], "config": conn["config"], "access_roles": None}
    assert admin.patch(f"/connections/{conn['id']}", json=edit).status_code == 422
    credential = {"name": "lake", "provider": "azure", "settings": {}, "secret": "s", "access_roles": None}
    assert admin.post("/cloud-credentials", json=credential).status_code == 422
    assert [c["name"] for c in admin.get("/connections").json()] == [conn["name"]]


@pytest.mark.parametrize("method, path, body", ROUTES)
def test_a_connection_for_admins_only_refuses_a_member_everywhere_its_credentials_go(
    admin, as_member, method, path, body
):
    conn = _connection(admin, access_teams=[])
    r = as_member.request(method, path.format(id=conn["id"]), json=body)
    assert r.status_code == 403
    assert "don't have access" in r.json()["detail"]


# --- a team is a grant of what is restricted to it (#265, #525) ---


def _role(admin, name, permissions):
    r = admin.post("/roles", json={"name": name, "permissions": permissions})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _team(admin, name, emails=()):
    ids = {u["email"]: u["id"] for u in admin.get("/users").json()}
    r = admin.post("/teams", json={"name": name, "member_ids": [ids[email] for email in emails]})
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.fixture
def helpdesk(admin, new_client, api_engine, tenant):
    # Helpdesk holds everything Finance's role does and manages users besides, so by permissions
    # alone a teller's account is one Helpdesk may reset. The teller is in the Finance team.
    use = ["connections:view", "connections:use", "connections:test"]
    finance = _role(admin, "finance", use)
    desk = _role(admin, "helpdesk", [*use, "users:view", "users:update", "users:delete"])
    client = new_client()
    login(client, _user_with_role(api_engine, tenant.id, desk, "desk@b.com"))
    teller = _user_with_role(api_engine, tenant.id, finance, "teller@b.com")
    ids = {u["email"]: u["id"] for u in admin.get("/users").json()}
    return SimpleNamespace(
        client=client,
        team=_team(admin, "Finance", [teller.email]),
        teller=ids[teller.email],
        desk=ids["desk@b.com"],
    )


REACH = "You can't change a user who is in a team you are not in"


def test_nobody_takes_over_an_account_in_a_team_they_are_not_in(admin, helpdesk):
    conn = _connection(admin, access_teams=[helpdesk.team])
    assert helpdesk.client.post(f"/connections/{conn['id']}/test").status_code == 403

    reset = helpdesk.client.patch(f"/users/{helpdesk.teller}", json={"password": "password456"})
    removed = helpdesk.client.delete(f"/users/{helpdesk.teller}")

    assert (reset.status_code, reset.json()["detail"]) == (403, REACH)
    assert removed.status_code == 403


def test_someone_in_the_team_too_may_reset_its_members(admin, helpdesk):
    # Nothing the actor couldn't already use.
    _connection(admin, access_teams=[helpdesk.team])
    joined = admin.patch(f"/teams/{helpdesk.team}", json={"member_ids": [helpdesk.teller, helpdesk.desk]})
    assert joined.status_code == 200, joined.text

    reset = helpdesk.client.patch(f"/users/{helpdesk.teller}", json={"password": "password456"})

    assert reset.status_code == 200, reset.text


def test_an_admin_resets_anyone_in_any_team(admin, helpdesk):
    r = admin.patch(f"/users/{helpdesk.teller}", json={"password": "password456"})
    assert r.status_code == 200, r.text


def test_a_role_gives_no_connection(admin, helpdesk, new_client, api_engine, tenant):
    # A team says which connections; a role only what may be done with them.
    conn = _connection(admin, access_teams=[helpdesk.team])
    same_role = new_client()
    login(same_role, _user_with_role(api_engine, tenant.id, _role_of(admin, "finance"), "clerk@b.com"))
    assert same_role.post(f"/connections/{conn['id']}/test").status_code == 403


def _role_of(admin, name):
    (found,) = (r["id"] for r in admin.get("/roles").json() if r["name"] == name)
    return found


def test_testing_a_connection_is_gated_too(admin, new_client, api_engine, tenant):
    role = admin.post("/roles", json={"name": "testers", "permissions": ["connections:view", "connections:test"]})
    assert role.status_code == 201, role.text
    tester = new_client()
    login(tester, _user_with_role(api_engine, tenant.id, role.json()["id"], "tester@b.com"))
    conn = _connection(admin, access_teams=[])
    assert tester.post(f"/connections/{conn['id']}/test").status_code == 403


def test_a_member_still_sees_a_restricted_connection_marked_unusable(admin, as_member):
    conn = _connection(admin, access_teams=[])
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
    conn = _connection(admin, access_teams=[_team(admin, "Others")])
    assert editor.patch(f"/connections/{conn['id']}", json={"name": "x", "config": CFG}).status_code == 403
    assert editor.delete(f"/connections/{conn['id']}").status_code == 403
    # In a team it lists, the same user can.
    admin.patch(
        f"/connections/{conn['id']}",
        json={"name": conn["name"], "config": CFG, "access_teams": [_team(admin, "Editors", ["editor@b.com"])]},
    )
    assert editor.patch(f"/connections/{conn['id']}", json={"name": "renamed", "config": CFG}).status_code == 200


def test_listing_a_team_lets_its_members_use_it(admin, as_member, member):
    conn = _connection(admin, access_teams=[_team(admin, "Analysts", [member.email])])
    assert as_member.get("/connections").json()[0]["usable"] is True
    assert _not_refused(as_member.get(f"/connections/{conn['id']}/streams"))


# --- setting it ---


def test_only_known_teams_can_be_listed(admin, api_engine):
    from ferryman.db.models.team import Team
    from ferryman.db.models.tenant import Tenant

    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        elsewhere = Team(id=uuid.uuid4(), tenant_id=other.id, name="Theirs")
        s.add(other)
        s.flush()
        s.add(elsewhere)
        s.commit()
        theirs = str(elsewhere.id)
    body = {"name": "s", "roles": ["source"], "connector": "postgres", "config": CFG}
    # A role is not a team, and neither is another organization's team.
    for unknown in ("nope", "MEMBER", theirs):
        r = admin.post("/connections", json={**body, "access_teams": [unknown]})
        assert (r.status_code, r.json()["detail"]) == (400, f"Unknown teams: {unknown}")


def test_a_stored_team_that_no_longer_exists_is_dropped_when_sent_back(admin, api_engine):
    # #266: an id left in the list by something deleted. The form sends the stored list back with
    # no box to untick it, and every save was a 400 until the connection was opened to everyone.
    from ferryman.db.models.connection import Connection

    gone = str(uuid.uuid4())
    kept = _team(admin, "Analysts")
    conn = _connection(admin, access_teams=[kept])
    with Session(api_engine) as s:
        s.get(Connection, uuid.UUID(conn["id"])).access_teams = [gone, kept]
        s.commit()

    saved = admin.patch(
        f"/connections/{conn['id']}", json={"name": conn["name"], "config": CFG, "access_teams": [gone, kept]}
    )

    assert (saved.status_code, saved.json()["access_teams"]) == (200, [kept])
    # Only what was stored: an id never there is still refused, and so is the gone one from now on.
    for unknown in (str(uuid.uuid4()), gone):
        r = admin.patch(
            f"/connections/{conn['id']}", json={"name": conn["name"], "config": CFG, "access_teams": [unknown]}
        )
        assert (r.status_code, r.json()["detail"]) == (400, f"Unknown teams: {unknown}")


def test_an_update_keeps_the_list_unless_it_is_sent_and_null_opens_it(admin):
    conn = _connection(admin, access_teams=[])
    kept = admin.patch(f"/connections/{conn['id']}", json={"name": "renamed", "config": CFG}).json()
    assert kept["access_teams"] == []
    opened = admin.patch(
        f"/connections/{conn['id']}", json={"name": "renamed", "config": CFG, "access_teams": None}
    ).json()
    assert opened["access_teams"] is None


def test_the_options_are_the_organization_s_teams(admin):
    admin.post("/roles", json={"name": "analysts", "permissions": ["connections:view"]})
    _team(admin, "Warehouse")
    _team(admin, "Finance")
    names = [o["name"] for o in admin.get("/connections/access-teams").json()]
    assert names == ["Finance", "Warehouse"]


def test_changing_access_is_audited_by_field_name(admin, api_engine):
    conn = _connection(admin)
    admin.patch(f"/connections/{conn['id']}", json={"name": conn["name"], "config": CFG, "access_teams": []})
    with Session(api_engine) as s:
        event = s.scalars(sa.select(AuditEvent).filter_by(action="connection.update")).one()
    assert "access_teams" in event.detail["fields"]


# --- pipelines on a restricted connection ---


def test_a_member_cannot_build_a_pipeline_on_a_connection_they_cannot_use(admin, as_member):
    src = _connection(admin, access_teams=[])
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


LOSS = {"column": "at", "kind": "FRACTION_CUT", "from": "timestamp(9)", "to": "timestamp(6)", "key": False}
CHANGES = [
    ("PATCH", "/pipelines/{id}", {"name": "renamed"}),
    ("PATCH", "/pipelines/{id}", {"primary_key_columns": ["id", "region"]}),
    ("POST", "/pipelines/{id}/data-loss/acknowledge", {"losses": [LOSS]}),
    ("POST", "/pipelines/{id}/pause", None),
    ("POST", "/pipelines/{id}/resume", None),
    ("POST", "/pipelines/{id}/disable", None),
    ("POST", "/pipelines/{id}/enable", None),
    ("POST", "/pipelines/{id}/runs", None),
    ("PUT", "/pipelines/{id}/restart", {"from": "start"}),
    ("DELETE", "/pipelines/{id}/restart", None),
    ("DELETE", "/pipelines/{id}", None),
]


@pytest.mark.parametrize("side", ["source", "destination"])
@pytest.mark.parametrize("method, path, body", CHANGES)
def test_changing_or_running_a_pipeline_needs_both_its_connections(admin, new_client, side, method, path, body):
    # #525: a pipeline on a team's connection is that team's to change and run. Admin holds every
    # permission; a key made by one, which lists neither connection, stands for anyone outside.
    src = _connection(admin, access_teams=[] if side == "source" else ...)
    dst = _connection(admin, role="destination", access_teams=[] if side == "destination" else ...)
    p = _pipeline(admin, src["id"], dst["id"])
    restricted = src if side == "source" else dst
    grants = ("pipelines:view", "pipelines:update", "pipelines:operate", "pipelines:delete", "runs:view")
    outside = _as_key(new_client, _key(admin, permissions=grants))

    r = outside.request(method, path.format(id=p["id"]), json=body)

    assert (r.status_code, r.json()["detail"]) == (
        403,
        f"You don't have access to the connection '{restricted['name']}'",
    )


def test_a_team_s_member_changes_and_runs_its_pipelines_and_others_only_see_them(
    admin, as_member, member, new_client, api_engine, tenant
):
    team = _team(admin, "Analysts", [member.email])
    src = _connection(admin, access_teams=[team])
    dst = _connection(admin, role="destination")
    p = _pipeline(admin, src["id"], dst["id"])
    outsider = new_client()
    login(outsider, _user_with_role(api_engine, tenant.id, "MEMBER", "outsider@b.com"))

    assert as_member.post(f"/pipelines/{p['id']}/pause").status_code == 200
    assert as_member.post(f"/pipelines/{p['id']}/resume").status_code == 200
    assert as_member.post(f"/pipelines/{p['id']}/runs").status_code == 201
    assert outsider.post(f"/pipelines/{p['id']}/pause").status_code == 403
    # Everyone still sees it, and is told whether it is theirs to act on.
    assert [(x["name"], x["usable"]) for x in outsider.get("/pipelines").json()] == [("p1", False)]
    assert outsider.get(f"/pipelines/{p['id']}").json()["usable"] is False
    assert as_member.get(f"/pipelines/{p['id']}").json()["usable"] is True
    assert outsider.get(f"/pipelines/{p['id']}/runs").status_code == 200


def test_canceling_a_run_needs_the_pipeline_s_connections(admin, as_member, new_client):
    src = _connection(admin, access_teams=[])
    dst = _connection(admin, role="destination")
    p = _pipeline(admin, src["id"], dst["id"])
    run = admin.post(f"/pipelines/{p['id']}/runs").json()

    assert as_member.post(f"/runs/{run['id']}/cancel").status_code == 403
    assert admin.post(f"/runs/{run['id']}/cancel").status_code == 200


def test_deleting_a_pipeline_needs_its_connections_with_or_without_its_table(new_client, admin, api_engine, tenant):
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
    dst = _connection(admin, role="destination", access_teams=[])
    p = _pipeline(admin, src["id"], dst["id"])
    for query in ("", "?drop_destination_table=true"):
        assert cleaner.delete(f"/pipelines/{p['id']}{query}").status_code == 403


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
    restricted = _connection(admin, access_teams=[_team(admin, "Analysts")])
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
    secret = _connection(admin, access_teams=[])
    r = maker.post(
        "/api-keys", json={"name": "k", "permissions": ["connections:view"], "connection_ids": [secret["id"]]}
    )
    assert r.status_code == 403
    r = maker.post(
        "/api-keys", json={"name": "k", "permissions": ["connections:view"], "connection_ids": [str(uuid.uuid4())]}
    )
    assert r.status_code == 400


def test_rotating_a_key_drops_a_connection_deleted_since(admin):
    conn = _connection(admin, access_teams=[_team(admin, "Analysts")])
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


def test_moving_a_connection_needs_the_other_connection_of_each_pipeline_it_moves(
    admin, as_member, member, new_client, api_engine, tenant
):
    # #525: someone who may use only the destination doesn't restart a pipeline on a source that
    # is another team's by moving the destination.
    role = admin.post(
        "/roles",
        json={
            "name": "Movers",
            "permissions": [
                "connections:view",
                "connections:use",
                "connections:update",
                "pipelines:update",
                "pipelines:view",
                "runs:view",
            ],
        },
    ).json()
    mover = new_client()
    login(mover, _user_with_role(api_engine, tenant.id, role["id"], "mover@x.com"))
    src = _connection(admin, access_teams=[_team(admin, "Analysts", [member.email])])
    dst = _connection(admin, role="destination")
    _pipeline(admin, src["id"], dst["id"])
    move = {"name": dst["name"], "config": {**dst["config"], "password": "p", "host": "elsewhere"}}

    refused = mover.patch(f"/connections/{dst['id']}?dry_run=true", json=move)
    saved = mover.patch(f"/connections/{dst['id']}", json=move)

    assert (refused.status_code, saved.status_code) == (403, 403)
    assert saved.json()["detail"] == "This change moves pipelines on a connection you don't have access to: p1"
    assert admin.get(f"/connections/{dst['id']}").json()["config"]["host"] == "h"
    assert (
        mover.patch(f"/connections/{dst['id']}", json={"name": "renamed", "config": dst["config"]}).status_code == 200
    )
    assert admin.patch(f"/connections/{dst['id']}", json={**move, "name": "renamed"}).status_code == 200


_KEY_BODY = {"name": "made-by-key", "roles": ["source"], "connector": "postgres", "config": CFG}
_MAKES = ("connections:view", "connections:create", "connections:update", "connections:use")


def _as_key(new_client, key):
    client = new_client(csrf=False)
    client.headers["Authorization"] = f"Bearer {key['token']}"
    return client


def test_a_key_may_use_the_restricted_connection_it_creates(admin, new_client):
    # #425: files applied with a key make connections restricted to teams, and the key that made
    # one was then refused its every use. It gave the credentials itself: it gains nothing.
    maker = _key(admin, permissions=_MAKES)
    team = _team(admin, "Analysts")
    made = _as_key(new_client, maker).post("/connections", json={**_KEY_BODY, "access_teams": [team]})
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
    # Open, it was the key's to use; closing it to some teams takes nothing from the key.
    open_ = _connection(admin)
    maker = _key(admin, permissions=_MAKES)
    key = _as_key(new_client, maker)
    stored = key.get(f"/connections/{open_['id']}").json()
    edited = key.patch(
        f"/connections/{open_['id']}", json={"name": stored["name"], "config": stored["config"], "access_teams": []}
    )
    assert (edited.status_code, edited.json()["usable"]) == (200, True)
    assert key.post(f"/connections/{open_['id']}/pause").status_code == 200


def test_a_dry_run_gives_a_key_nothing(admin, new_client):
    open_ = _connection(admin)
    maker = _key(admin, permissions=_MAKES)
    key = _as_key(new_client, maker)
    stored = key.get(f"/connections/{open_['id']}").json()
    body = {"name": stored["name"], "config": stored["config"], "access_teams": []}
    assert key.patch(f"/connections/{open_['id']}?dry_run=true", json=body).status_code == 200
    assert admin.get("/api-keys").json()[0]["connection_ids"] == []


def test_a_key_gains_no_connection_it_could_not_use_by_editing_it(admin, new_client):
    closed = _connection(admin, access_teams=[])
    maker = _key(admin, permissions=_MAKES)
    key = _as_key(new_client, maker)
    stored = admin.get(f"/connections/{closed['id']}").json()
    body = {"name": stored["name"], "config": stored["config"], "access_teams": [_team(admin, "Analysts")]}
    assert key.patch(f"/connections/{closed['id']}", json=body).status_code == 403
    assert admin.get("/api-keys").json()[0]["connection_ids"] == []


def test_a_key_that_creates_a_restricted_connection_under_a_taken_name_is_told_so(admin, new_client):
    _connection(admin, name="made-by-key")
    maker = _key(admin, permissions=_MAKES)
    again = _as_key(new_client, maker).post("/connections", json={**_KEY_BODY, "access_teams": []})
    assert (again.status_code, again.json()["detail"]) == (409, "A connection named made-by-key already exists")


def test_a_deleted_connection_leaves_no_key_s_list(admin, new_client):
    maker = _key(admin, permissions=(*_MAKES, "connections:delete"))
    key = _as_key(new_client, maker)
    made = key.post("/connections", json={**_KEY_BODY, "access_teams": []}).json()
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
    body = {"name": stored["name"], "config": stored["config"], "access_teams": []}
    assert key.patch(f"/connections/{open_['id']}", json=body).status_code == 200

    rotated = session.post(f"/api-keys/{made.json()['id']}/rotate", json={})
    assert (rotated.status_code, rotated.json()["connection_ids"]) == (200, [])


def test_an_editor_who_cannot_create_pre_flights_only_the_pipeline_they_edit(new_client, admin, api_engine, tenant):
    # The edit form asks pre-flight what a change loses (#264): pipelines:update answers for that
    # pipeline's own route, and for nothing a create would be asked for.
    src, dst = _connection(admin)["id"], _connection(admin, role="destination")["id"]
    pipeline = _pipeline(admin, src, dst)
    editor = new_client()
    role = _role(
        admin, "editors", ["pipelines:view", "runs:view", "pipelines:update", "connections:view", "connections:use"]
    )
    login(editor, _user_with_role(api_engine, tenant.id, role, "editor@b.com"))
    body = {
        "source_connection_id": src,
        "destination_connection_id": dst,
        "read_strategy": "FULL_LOAD",
        "write_mode": "MERGE",
        "delete_strategy": "IGNORE",
        "primary_key_columns": ["id"],
    }
    assert editor.post("/pipelines/validate", json=body).status_code == 403
    named = editor.post("/pipelines/validate", json={**body, "pipeline_id": pipeline["id"]})
    assert named.status_code == 200, named.text
    other = _connection(admin, name="another source")["id"]
    moved = {**body, "pipeline_id": pipeline["id"], "source_connection_id": other}
    assert editor.post("/pipelines/validate", json=moved).status_code == 403
    assert (
        editor.post("/pipelines/validate", json={**body, "pipeline_id": pipeline["id"], "stream": "x"}).status_code
        == 403
    )
    viewer = new_client()
    role = _role(admin, "viewers", ["pipelines:view", "runs:view", "connections:view", "connections:use"])
    login(viewer, _user_with_role(api_engine, tenant.id, role, "viewer@b.com"))
    assert viewer.post("/pipelines/validate", json={**body, "pipeline_id": pipeline["id"]}).status_code == 403


def test_a_key_s_addresses_are_changed_only_by_who_may_use_its_connections(admin, new_client, api_engine, tenant):
    # Lifting them opens the team's connection to anyone holding the key.
    role = _role(admin, "keymakers", ["api_keys:view", "api_keys:create", "connections:view", "connections:use"])
    maker = _user_with_role(api_engine, tenant.id, role, "maker@b.com")
    session = new_client()
    login(session, maker)
    closed = _connection(admin, access_teams=[_team(admin, "Analysts")])
    key = _key(admin, [closed["id"]], permissions=("connections:view", "connections:use"))
    body = {"allowed_ips": ["10.0.0.0/8"]}
    assert admin.patch(f"/api-keys/{key['id']}", json=body).status_code == 200

    assert session.patch(f"/api-keys/{key['id']}", json={"allowed_ips": []}).status_code == 403
    assert admin.get("/api-keys").json()[0]["allowed_ips"] == ["10.0.0.0/8"]

    _team(admin, "Makers", [maker.email])
    open_ = _key(admin, [_connection(admin)["id"]], permissions=("connections:view",))
    assert session.patch(f"/api-keys/{open_['id']}", json=body).status_code == 200


def test_a_delete_checks_access_again_on_the_locked_connection(api_engine, admin, tenant):
    # The route's own check can pass a moment before an Admin restricts the connection.
    conn = _connection(admin, access_teams=[])
    outsider = Principal(
        kind="user", id=uuid.uuid4(), tenant_id=tenant.id, name="m", permissions=frozenset({"connections:delete"})
    )
    with Session(api_engine) as s, pytest.raises(HTTPException) as refused:
        connections_service.delete_connection(s, outsider, uuid.UUID(conn["id"]))
    assert refused.value.status_code == 403
    assert admin.get(f"/connections/{conn['id']}").status_code == 200
