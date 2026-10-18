import uuid

from sqlalchemy.orm import Session

from dataroute.api.security import hash_password
from dataroute.db.models.user import User


def _login(client, who):
    r = client.post("/auth/login", json={"email": who.email, "password": who.password})
    assert r.status_code == 200, r.text


def _add_user(api_engine, tenant, email, role_key, password="pw-12345678"):
    with Session(api_engine) as s:
        u = User(id=uuid.uuid4(), tenant_id=tenant.id, email=email,
                 password_hash=hash_password(password), role=role_key)
        s.add(u)
        s.commit()
        return type("W", (), {"id": u.id, "email": email, "password": password})()


def _role(client, name, permissions):
    r = client.post("/roles", json={"name": name, "permissions": list(permissions)})
    assert r.status_code == 201, r.text
    return r.json()


def _as(role_perms, client, user, new_client, api_engine, tenant, email="limited@x.com"):
    _login(client, user)
    role = _role(client, f"Role for {email}", role_perms)
    who = _add_user(api_engine, tenant, email, role["id"])
    c = new_client()
    _login(c, who)
    return c, who, role


USERS_ADMIN = ("users:view", "users:create", "users:update", "users:set_role", "users:delete",
               "roles:view")


def test_a_user_manager_cannot_reset_an_administrators_password(client, user, new_client, api_engine, tenant):
    c, _, _ = _as(USERS_ADMIN, client, user, new_client, api_engine, tenant)
    r = c.patch(f"/users/{user.id}", json={"password": "taken-over-1"})
    assert r.status_code == 403
    assert "more than yours" in r.json()["detail"]
    client.post("/auth/logout")
    assert client.post("/auth/login", json={"email": user.email, "password": user.password}).status_code == 200


def test_a_user_manager_cannot_delete_or_demote_an_administrator(client, user, new_client, api_engine, tenant):
    c, _, _ = _as(USERS_ADMIN, client, user, new_client, api_engine, tenant)
    assert c.delete(f"/users/{user.id}").status_code == 403
    assert c.put(f"/users/{user.id}/role", json={"role": "MEMBER"}).status_code == 403


def test_a_user_manager_cannot_make_anyone_an_administrator(client, user, new_client, api_engine, tenant):
    c, _, _ = _as(USERS_ADMIN, client, user, new_client, api_engine, tenant)
    small = _role(client, "Seeing roles", ("roles:view",))
    target = _add_user(api_engine, tenant, "small@x.com", small["id"])
    r = c.put(f"/users/{target.id}/role", json={"role": "ADMIN"})
    assert r.status_code == 403 and "can't grant" in r.json()["detail"]
    r = c.post("/users", json={"email": "n@x.com", "password": "password-1", "role": "ADMIN"})
    assert r.status_code == 403 and "can't grant" in r.json()["detail"]


def test_a_user_manager_may_hand_out_a_role_that_allows_no_more_than_their_own(client, user, member, new_client, api_engine, tenant):
    c, _, _ = _as(USERS_ADMIN + ("pipelines:view", "runs:view"), client, user, new_client, api_engine, tenant)
    viewers = _role(client, "Viewers", ("pipelines:view", "runs:view"))
    r = c.put(f"/users/{member.id}/role", json={"role": viewers["id"]})
    assert r.status_code == 403  # member holds more than viewers; acting on them needs ⊇ theirs

    plain = _add_user(api_engine, tenant, "plain@x.com", viewers["id"])
    other = _role(client, "Runs only", ("runs:view",))
    r = c.put(f"/users/{plain.id}/role", json={"role": other["id"]})
    assert r.status_code == 200 and r.json()["role_name"] == "Runs only"
    r = c.post("/users", json={"email": "n@x.com", "password": "password-1", "role": viewers["id"]})
    assert r.status_code == 201 and r.json()["role_name"] == "Viewers"


def test_a_custom_role_can_be_assigned_by_an_admin_and_shows_by_name(client, user, member):
    _login(client, user)
    role = _role(client, "Operators", ("pipelines:view", "runs:view", "pipelines:operate"))
    r = client.put(f"/users/{member.id}/role", json={"role": role["id"]})
    assert r.status_code == 200
    listed = {u["email"]: u for u in client.get("/users").json()}
    assert listed[member.email]["role_name"] == "Operators"
    assert listed[member.email]["role"] == role["id"]


def test_each_user_permission_is_checked_on_its_own(client, user, member, new_client, api_engine, tenant):
    c, _, _ = _as(("users:view", "roles:view", "users:update"), client, user, new_client, api_engine, tenant)
    assert c.get("/users").status_code == 200
    assert c.patch(f"/users/{member.id}", json={"password": "new-password"}).status_code == 403  # member > role
    assert c.put(f"/users/{member.id}/role", json={"role": "MEMBER"}).status_code == 403
    assert c.post("/users", json={"email": "n@x.com", "password": "password-1", "role": "MEMBER"}).status_code == 403
    assert c.delete(f"/users/{member.id}").status_code == 403


def test_a_custom_role_user_cannot_edit_themselves_into_more_power(client, user, new_client, api_engine, tenant):
    c, who, _ = _as(USERS_ADMIN, client, user, new_client, api_engine, tenant)
    assert c.put(f"/users/{who.id}/role", json={"role": "ADMIN"}).status_code == 409
