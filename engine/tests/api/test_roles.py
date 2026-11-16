import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from tests.api.conftest import login

from ferryman.api.security import hash_password
from ferryman.db.models.audit import AuditEvent
from ferryman.db.models.tenant import Tenant
from ferryman.db.models.user import User


def _role(client, name="Operators", permissions=("pipelines:view", "runs:view"), **extra):
    return client.post("/roles", json={"name": name, "permissions": list(permissions), **extra})


def _add_user(api_engine, tenant, email, role_key, password="pw-12345678"):
    with Session(api_engine) as s:
        u = User(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            email=email,
            password_hash=hash_password(password),
            role=role_key,
        )
        s.add(u)
        s.commit()
        return type("W", (), {"id": u.id, "email": email, "password": password})()


def test_roles_need_a_login(client):
    assert client.get("/roles").status_code == 401


def test_the_built_in_roles_are_listed_first_and_locked(client, user, member):
    login(client, user)
    roles = client.get("/roles").json()
    assert [r["id"] for r in roles[:2]] == ["ADMIN", "MEMBER"]
    assert all(r["builtin"] for r in roles[:2])
    admin, mem = roles[0], roles[1]
    assert "roles:delete" in admin["permissions"]
    assert "pipelines:delete" not in mem["permissions"]
    assert admin["user_count"] == 1 and mem["user_count"] == 1


def test_a_member_cannot_see_roles_or_change_them(client, member):
    login(client, member)
    assert client.get("/roles").status_code == 403
    assert _role(client).status_code == 403
    assert client.get("/roles/permissions").status_code == 403


def test_the_permission_catalog_explains_each_permission_and_what_it_needs(client, user):
    login(client, user)
    catalog = client.get("/roles/permissions").json()
    by_key = {c["permission"]: c for c in catalog}
    assert by_key["pipelines:delete"]["implies"] == ["pipelines:view", "runs:view"] or set(
        by_key["pipelines:delete"]["implies"]
    ) >= {"pipelines:view"}
    assert all(c["description"] for c in catalog)
    assert "users:manage" not in by_key


def test_creating_a_role(client, user):
    login(client, user)
    r = _role(client, "Operators", ("pipelines:view", "runs:view", "pipelines:operate"), description="On call")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["name"] == "Operators" and body["builtin"] is False and body["user_count"] == 0
    assert body["description"] == "On call"
    assert sorted(body["permissions"]) == ["pipelines:operate", "pipelines:view", "runs:view"]
    assert any(x["id"] == body["id"] for x in client.get("/roles").json())


def test_a_role_must_hold_what_each_of_its_permissions_needs(client, user):
    login(client, user)
    r = _role(client, "Deleters", ("pipelines:delete",))
    assert r.status_code == 400
    assert "pipelines:delete requires" in r.json()["detail"]


def test_an_unknown_permission_is_refused(client, user):
    login(client, user)
    r = _role(client, "Odd", ("pipelines:view", "runs:view", "pipelines:fly"))
    assert r.status_code == 400 and "pipelines:fly" in r.json()["detail"]


@pytest.mark.parametrize("name", ["", "   ", "x" * 61])
def test_a_name_is_1_to_60_characters_once_trimmed(client, user, name):
    login(client, user)
    assert _role(client, name).status_code == 422
    role = _role(client, "  Operators  ").json()
    assert role["name"] == "Operators"
    assert client.patch(f"/roles/{role['id']}", json={"name": name}).status_code == 422


@pytest.mark.parametrize("name", ["admin", "Member", "ADMIN"])
def test_a_built_in_role_s_name_is_refused(client, user, name):
    login(client, user)
    assert _role(client, name).status_code == 409


def test_a_name_is_unique_per_tenant_ignoring_case(client, user):
    login(client, user)
    assert _role(client, "Operators").status_code == 201
    assert _role(client, "operators").status_code == 409


def test_the_same_name_can_exist_in_another_tenant(client, user, new_client, api_engine):
    login(client, user)
    assert _role(client, "Operators").status_code == 201
    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.flush()
        s.add(
            User(id=uuid.uuid4(), tenant_id=other.id, email="o@x.com", password_hash=hash_password("pw"), role="ADMIN")
        )
        s.commit()
    outsider = new_client()
    outsider.post("/auth/login", json={"email": "o@x.com", "password": "pw"})
    assert _role(outsider, "Operators").status_code == 201
    assert [r["name"] for r in outsider.get("/roles").json() if not r["builtin"]] == ["Operators"]


def test_one_tenant_cannot_read_or_touch_anothers_role(client, user, new_client, api_engine):
    login(client, user)
    role_id = _role(client, "Operators").json()["id"]
    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.flush()
        s.add(
            User(id=uuid.uuid4(), tenant_id=other.id, email="o@x.com", password_hash=hash_password("pw"), role="ADMIN")
        )
        s.commit()
    outsider = new_client()
    outsider.post("/auth/login", json={"email": "o@x.com", "password": "pw"})
    assert outsider.patch(f"/roles/{role_id}", json={"name": "Hijacked"}).status_code == 404
    assert outsider.delete(f"/roles/{role_id}").status_code == 404


def test_editing_a_role_changes_what_its_users_may_do_at_once(client, user, new_client, api_engine, tenant):
    login(client, user)
    role = _role(client, "Viewers", ("pipelines:view", "runs:view")).json()
    viewer = _add_user(api_engine, tenant, "viewer@x.com", role["id"])
    vc = new_client()
    login(vc, viewer)
    assert vc.get("/pipelines").status_code == 200
    assert vc.post("/pipelines/validate", json={}).status_code == 403

    client.patch(f"/roles/{role['id']}", json={"permissions": ["runs:view"]})

    assert vc.get("/pipelines").status_code == 403
    assert vc.get("/runs").status_code == 200


def test_a_custom_role_grants_exactly_its_permissions(client, user, new_client, api_engine, tenant):
    login(client, user)
    role = _role(client, "Operators", ("pipelines:view", "runs:view", "pipelines:operate")).json()
    op = _add_user(api_engine, tenant, "op@x.com", role["id"])
    oc = new_client()
    login(oc, op)
    me = oc.get("/me").json()
    assert sorted(me["permissions"]) == ["pipelines:operate", "pipelines:view", "runs:view"]
    assert me["role_name"] == "Operators"
    assert oc.delete(f"/pipelines/{uuid.uuid4()}").status_code == 403
    assert oc.post(f"/pipelines/{uuid.uuid4()}/pause").status_code == 404
    assert oc.get("/connections").status_code == 403


def test_a_user_whose_role_was_removed_holds_nothing(client, user, new_client, api_engine, tenant):
    ghost = _add_user(api_engine, tenant, "ghost@x.com", str(uuid.uuid4()))
    gc = new_client()
    login(gc, ghost)
    assert gc.get("/me").json()["permissions"] == []
    assert gc.get("/pipelines").status_code == 403


def test_updating_a_role(client, user):
    login(client, user)
    role = _role(client).json()
    r = client.patch(
        f"/roles/{role['id']}", json={"name": "Watchers", "description": "x", "permissions": ["runs:view"]}
    )
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Watchers" and r.json()["permissions"] == ["runs:view"]


def test_an_update_is_checked_like_a_create(client, user):
    login(client, user)
    role = _role(client).json()
    assert client.patch(f"/roles/{role['id']}", json={"permissions": ["pipelines:delete"]}).status_code == 400
    assert client.patch(f"/roles/{role['id']}", json={"name": "member"}).status_code == 409
    _role(client, "Taken")
    assert client.patch(f"/roles/{role['id']}", json={"name": "taken"}).status_code == 409
    assert client.patch(f"/roles/{role['id']}", json={"name": "Operators"}).status_code == 200


def test_the_built_in_roles_cannot_be_changed_or_deleted(client, user):
    login(client, user)
    for key in ("ADMIN", "MEMBER"):
        assert client.patch(f"/roles/{key}", json={"permissions": ["runs:view"]}).status_code == 409
        assert client.delete(f"/roles/{key}").status_code == 409


def test_a_role_in_use_cannot_be_deleted(client, user, api_engine, tenant):
    login(client, user)
    role = _role(client).json()
    _add_user(api_engine, tenant, "a@x.com", role["id"])
    _add_user(api_engine, tenant, "b@x.com", role["id"])
    r = client.delete(f"/roles/{role['id']}")
    assert r.status_code == 409 and "2 users" in r.json()["detail"]
    assert client.get("/roles").json()[-1]["user_count"] == 2


def test_a_role_a_connection_or_cloud_credential_is_restricted_to_cannot_be_deleted(client, user):
    # #266: deleted, its id stayed in their access_roles, where no form could untick it.
    login(client, user)
    role = _role(client).json()
    config = {"host": "h", "dbname": "d", "user": "u", "password": "p"}
    conn = client.post(
        "/connections",
        json={
            "name": "dw",
            "roles": ["source"],
            "connector": "postgres",
            "config": config,
            "access_roles": [role["id"], "MEMBER"],
        },
    ).json()
    credential = client.post(
        "/cloud-credentials",
        json={
            "name": "lake",
            "provider": "azure",
            "secret": "s3cret-value",
            "access_roles": [role["id"]],
            "settings": {
                "directory_id": "11111111-2222-3333-4444-555555555555",
                "client_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            },
        },
    ).json()

    r = client.delete(f"/roles/{role['id']}")

    assert (r.status_code, r.json()["detail"]) == (
        409,
        "Restricted to this role: connection dw, cloud credential lake. Take the role off them first.",
    )
    client.patch(f"/connections/{conn['id']}", json={"name": "dw", "config": config, "access_roles": ["MEMBER"]})
    assert "cloud credential lake" in client.delete(f"/roles/{role['id']}").json()["detail"]
    client.patch(f"/cloud-credentials/{credential['id']}", json={"access_roles": []})
    assert client.delete(f"/roles/{role['id']}").status_code == 204


def test_an_unused_role_can_be_deleted(client, user):
    login(client, user)
    role = _role(client).json()
    assert client.delete(f"/roles/{role['id']}").status_code == 204
    assert all(r["id"] != role["id"] for r in client.get("/roles").json())
    assert client.delete(f"/roles/{role['id']}").status_code == 404


def test_an_unknown_role_is_a_404(client, user):
    login(client, user)
    assert client.patch(f"/roles/{uuid.uuid4()}", json={"name": "x"}).status_code == 404
    assert client.patch("/roles/not-a-role", json={"name": "x"}).status_code == 404


# --- who may grant what -------------------------------------------------


def _roles_admin(api_engine, tenant, client, user, new_client, perms):
    login(client, user)
    role = _role(client, "Role admins", perms).json()
    who = _add_user(api_engine, tenant, "ra@x.com", role["id"])
    c = new_client()
    login(c, who)
    return c, role


def test_nobody_can_put_a_permission_in_a_role_that_they_do_not_hold(client, user, new_client, api_engine, tenant):
    c, _ = _roles_admin(
        api_engine, tenant, client, user, new_client, ("roles:view", "roles:create", "pipelines:view", "runs:view")
    )
    r = _role(c, "Sneaky", ("pipelines:view", "runs:view", "connections:view"))
    assert r.status_code == 403
    assert "connections:view" in r.json()["detail"]
    assert _role(c, "Fine", ("pipelines:view", "runs:view")).status_code == 201


def test_nobody_can_edit_a_role_more_powerful_than_their_own(client, user, new_client, api_engine, tenant):
    c, _ = _roles_admin(
        api_engine,
        tenant,
        client,
        user,
        new_client,
        ("roles:view", "roles:update", "roles:delete", "pipelines:view", "runs:view"),
    )
    big = _role(client, "Big", ("pipelines:view", "runs:view", "connections:view")).json()
    assert c.patch(f"/roles/{big['id']}", json={"name": "Small"}).status_code == 403
    assert c.delete(f"/roles/{big['id']}").status_code == 403


def test_nobody_can_widen_a_smaller_role_beyond_what_they_hold(client, user, new_client, api_engine, tenant):
    c, _ = _roles_admin(
        api_engine, tenant, client, user, new_client, ("roles:view", "roles:update", "pipelines:view", "runs:view")
    )
    small = _role(client, "Small", ("runs:view",)).json()
    r = c.patch(f"/roles/{small['id']}", json={"permissions": ["runs:view", "connections:view"]})
    assert r.status_code == 403
    assert c.patch(f"/roles/{small['id']}", json={"permissions": ["pipelines:view", "runs:view"]}).status_code == 200


def test_you_cannot_edit_the_role_you_hold(client, user, new_client, api_engine, tenant):
    c, role = _roles_admin(
        api_engine, tenant, client, user, new_client, ("roles:view", "roles:update", "pipelines:view", "runs:view")
    )
    assert c.patch(f"/roles/{role['id']}", json={"permissions": ["roles:view"]}).status_code == 409


# --- audit ---------------------------------------------------------------


def test_role_changes_are_recorded_by_name(client, user, api_engine):
    login(client, user)
    role = _role(client, "Operators").json()
    client.patch(f"/roles/{role['id']}", json={"name": "Ops", "permissions": ["runs:view"]})
    client.delete(f"/roles/{role['id']}")

    with Session(api_engine) as s:
        events = {e.action: e for e in s.scalars(select(AuditEvent)) if e.action.startswith("role.")}

    assert events["role.create"].target_name == "Operators"
    assert events["role.update"].target_name == "Ops"
    assert sorted(events["role.update"].detail["fields"]) == ["name", "permissions"]
    assert events["role.delete"].target_name == "Ops"


def test_a_description_longer_than_its_column_is_refused(client, user):
    # It was a 500 on Postgres, whose column holds 255 characters.
    login(client, user)
    assert _role(client, description="x" * 256).status_code == 422
