import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from tests.api.conftest import join, login, new_user

from ferryman.api.security import hash_password
from ferryman.db.models.audit import AuditEvent
from ferryman.db.models.membership import Membership
from ferryman.db.models.tenant import Tenant
from ferryman.db.models.user import User
from ferryman.permissions import ROLE_PERMISSIONS, UserRole


@pytest.fixture
def other(api_engine):
    with Session(api_engine) as s:
        t = Tenant(id=uuid.uuid4(), name="harbor")
        s.add(t)
        s.commit()
        return t.id


@pytest.fixture
def in_both(api_engine, user, other):
    # The admin of acme is also a plain member of harbor.
    with Session(api_engine) as s:
        join(s, user.id, other, "MEMBER")
        s.commit()
    return user


def _choose(client, tenant_id):
    return client.post("/auth/organization", json={"organization_id": str(tenant_id)})


def test_someone_in_one_organization_is_in_it_as_soon_as_they_sign_in(client, user):
    r = client.post("/auth/login", json={"email": user.email, "password": user.password})
    me = r.json()
    assert (me["tenant_id"], me["tenant_name"], me["role"]) == (str(user.tenant_id), "acme", "ADMIN")
    assert me["organizations"] == [{"id": str(user.tenant_id), "name": "acme"}]
    assert client.get("/users").status_code == 200


def test_someone_in_several_is_in_none_until_they_choose(client, in_both, other, api_engine):
    r = client.post("/auth/login", json={"email": in_both.email, "password": in_both.password})
    me = r.json()
    assert r.status_code == 200
    assert (me["tenant_id"], me["tenant_name"], me["role"], me["role_name"], me["permissions"]) == (
        None,
        None,
        None,
        None,
        [],
    )
    assert [o["name"] for o in me["organizations"]] == ["acme", "harbor"]
    assert client.get("/me").json() == me
    # Nothing but their own account answers before the choice, and nothing is recorded yet.
    assert client.get("/users").status_code == 401
    assert client.get("/pipelines").status_code == 401
    with Session(api_engine) as s:
        assert s.scalars(select(AuditEvent)).all() == []


def test_a_request_refused_for_want_of_a_choice_keeps_the_session(client, in_both):
    login(client, in_both)
    assert client.get("/pipelines").status_code == 401
    assert client.get("/me").status_code == 200


def test_choosing_enters_the_organization_with_the_role_held_there(client, in_both, other, api_engine):
    login(client, in_both)
    me = _choose(client, other).json()
    assert (me["tenant_id"], me["tenant_name"], me["role"]) == (str(other), "harbor", "MEMBER")
    assert set(me["permissions"]) == set(ROLE_PERMISSIONS[UserRole.MEMBER])
    assert client.get("/users").status_code == 403
    with Session(api_engine) as s:
        (event,) = s.scalars(select(AuditEvent)).all()
        assert (event.tenant_id, event.action, event.detail) == (other, "auth.login", {"method": "password"})


def test_switching_changes_what_every_request_sees_and_is_recorded_there(client, in_both, other, api_engine):
    login(client, in_both)
    _choose(client, other)
    me = _choose(client, in_both.tenant_id).json()
    assert (me["tenant_name"], me["role"]) == ("acme", "ADMIN")
    assert [u["email"] for u in client.get("/users").json()] == [in_both.email]
    with Session(api_engine) as s:
        events = s.scalars(select(AuditEvent).order_by(AuditEvent.created_at, AuditEvent.id)).all()
        assert sorted((e.tenant_id == other, e.detail["method"]) for e in events) == [
            (False, "switch"),
            (True, "password"),
        ]


def test_choosing_the_organization_already_chosen_records_nothing_more(client, user, api_engine):
    login(client, user)
    assert _choose(client, user.tenant_id).json()["tenant_name"] == "acme"
    with Session(api_engine) as s:
        assert len(s.scalars(select(AuditEvent)).all()) == 1


def test_an_organization_one_is_not_in_is_unknown(client, user, other):
    login(client, user)
    assert _choose(client, other).status_code == 404
    assert _choose(client, uuid.uuid4()).status_code == 404
    assert client.get("/me").json()["tenant_name"] == "acme"


def test_choosing_needs_a_session_and_an_api_key_has_none(client):
    assert _choose(client, uuid.uuid4()).status_code == 401
    r = client.post(
        "/auth/organization", json={"organization_id": str(uuid.uuid4())}, headers={"Authorization": "Bearer drk_x"}
    )
    assert r.status_code == 403


def test_no_request_names_its_own_organization(client, in_both, other):
    # The organization is the session's choice: a tenant id sent any other way changes nothing.
    login(client, in_both)
    _choose(client, in_both.tenant_id)
    r = client.get("/users", params={"tenant_id": str(other)}, headers={"X-Tenant-Id": str(other)})
    assert [u["tenant_id"] for u in r.json()] == [str(in_both.tenant_id)]


def test_a_page_showing_another_organization_is_refused_not_obeyed(client, in_both, other):
    # A browser has one session. A tab left on the organization switched away from, or an answer
    # from before a switch that put the old cookie back, would act in the session's organization
    # while showing another (Copilot's review of #535). The web app says which one its page
    # shows; a difference refuses the request and names the session's, and never chooses it.
    login(client, in_both)
    _choose(client, other)
    stale = {"X-Ferryman-Organization": str(in_both.tenant_id)}

    read = client.get("/pipelines", headers=stale)
    write = client.post("/pipelines/00000000-0000-0000-0000-000000000000/pause", headers=stale)

    assert (read.status_code, read.headers["X-Ferryman-Organization"]) == (409, str(other))
    assert (write.status_code, write.headers["X-Ferryman-Organization"]) == (409, str(other))
    assert client.get("/pipelines", headers={"X-Ferryman-Organization": str(other)}).status_code == 200
    # The session's own routes still answer, so the page can catch up; and a key is never asked.
    assert client.get("/me", headers=stale).json()["tenant_id"] == str(other)
    assert client.get("/pipelines").status_code == 200


def test_leaving_an_organization_ends_the_session_that_was_in_it(client, in_both, other, api_engine):
    login(client, in_both)
    _choose(client, other)
    with Session(api_engine) as s:
        s.delete(s.get(Membership, (in_both.id, other)))
        s.commit()
    assert client.get("/pipelines").status_code == 401
    assert client.get("/me").status_code == 401


def test_an_account_in_no_organization_cannot_sign_in(client, api_engine):
    with Session(api_engine) as s:
        s.add(User(id=uuid.uuid4(), email="nowhere@b.com", password_hash=hash_password("pw")))
        s.commit()
    r = client.post("/auth/login", json={"email": "nowhere@b.com", "password": "pw"})
    assert (r.status_code, r.json()["detail"]) == (401, "Invalid email or password")


def test_adding_an_email_that_has_an_account_adds_it_as_it_is(client, new_client, user, other, api_engine):
    with Session(api_engine) as s:
        new_user(s, tenant_id=other, email="sam@b.com", password_hash=hash_password("their-own"), role="ADMIN")
        s.commit()
    login(client, user)
    r = client.post("/users", json={"email": "sam@b.com", "password": "ignored-pass", "role": "MEMBER"})
    assert (r.status_code, r.json()["existing"], r.json()["role"]) == (201, True, "MEMBER")
    # Their password is still their own, and they now choose between the two.
    theirs = new_client()
    assert theirs.post("/auth/login", json={"email": "sam@b.com", "password": "ignored-pass"}).status_code == 401
    me = theirs.post("/auth/login", json={"email": "sam@b.com", "password": "their-own"}).json()
    assert [o["name"] for o in me["organizations"]] == ["acme", "harbor"]
    # A second time, they are already here.
    assert client.post("/users", json={"email": "sam@b.com", "password": "ignored-pass"}).status_code == 409


def test_a_new_email_says_it_is_new(client, user):
    login(client, user)
    r = client.post("/users", json={"email": "new@b.com", "password": "s3cret-pass", "role": "MEMBER"})
    assert r.json()["existing"] is False


def test_removing_a_user_takes_them_out_of_this_organization_only(client, new_client, user, other, api_engine):
    with Session(api_engine) as s:
        sam = new_user(s, tenant_id=other, email="sam@b.com", password_hash=hash_password("pw"), role="ADMIN")
        join(s, sam.id, user.tenant_id, "MEMBER")
        s.commit()
        sam_id = sam.id
    login(client, user)
    assert client.delete(f"/users/{sam_id}").status_code == 204
    assert [u["email"] for u in client.get("/users").json()] == [user.email]
    me = new_client().post("/auth/login", json={"email": "sam@b.com", "password": "pw"}).json()
    assert (me["tenant_name"], [o["name"] for o in me["organizations"]]) == ("harbor", ["harbor"])


def test_removing_a_user_from_their_last_organization_deletes_the_account(client, user, member, api_engine):
    login(client, user)
    assert client.delete(f"/users/{member.id}").status_code == 204
    with Session(api_engine) as s:
        assert s.get(User, member.id) is None


def test_a_role_is_set_in_this_organization_only(client, user, other, api_engine):
    with Session(api_engine) as s:
        sam = new_user(s, tenant_id=other, email="sam@b.com", password_hash=hash_password("pw"), role="MEMBER")
        join(s, sam.id, user.tenant_id, "MEMBER")
        s.commit()
        sam_id = sam.id
    login(client, user)
    assert client.put(f"/users/{sam_id}/role", json={"role": "ADMIN"}).status_code == 200
    with Session(api_engine) as s:
        assert s.get(Membership, (sam_id, user.tenant_id)).role == "ADMIN"
        assert s.get(Membership, (sam_id, other)).role == "MEMBER"


def test_nobody_resets_the_password_of_someone_in_an_organization_they_are_not_in(client, user, other, api_engine):
    # The password is the account's everywhere: a reset from here would sign the admin of acme
    # in as an admin of harbor.
    with Session(api_engine) as s:
        sam = new_user(s, tenant_id=other, email="sam@b.com", password_hash=hash_password("pw"), role="ADMIN")
        join(s, sam.id, user.tenant_id, "MEMBER")
        s.commit()
        sam_id = sam.id
    login(client, user)
    r = client.patch(f"/users/{sam_id}", json={"password": "taken-over-1"})
    assert r.status_code == 403
    assert "organization you are not in" in r.json()["detail"]


def test_nobody_resets_the_password_of_someone_more_powerful_elsewhere(client, in_both, other, api_engine):
    # In harbor the actor is a member and sam an admin: acme's admin still can't reset it.
    with Session(api_engine) as s:
        sam = new_user(s, tenant_id=other, email="sam@b.com", password_hash=hash_password("pw"), role="ADMIN")
        join(s, sam.id, in_both.tenant_id, "MEMBER")
        s.commit()
        sam_id = sam.id
    login(client, in_both)
    _choose(client, in_both.tenant_id)
    assert client.patch(f"/users/{sam_id}", json={"password": "taken-over-1"}).status_code == 403
    with Session(api_engine) as s:
        s.get(Membership, (sam_id, other)).role = "MEMBER"
        s.commit()
    assert client.patch(f"/users/{sam_id}", json={"password": "now-allowed-1"}).status_code == 200


def test_an_admin_creates_an_organization_and_becomes_its_admin(client, user, api_engine):
    login(client, user)
    r = client.post("/organizations", json={"name": "  Harbor  "})
    assert (r.status_code, r.json()["name"]) == (201, "Harbor")
    new_id = r.json()["id"]
    assert [o["name"] for o in client.get("/me").json()["organizations"]] == ["Harbor", "acme"]
    # Still in the organization it was made from, where the making is recorded.
    assert client.get("/me").json()["tenant_name"] == "acme"
    with Session(api_engine) as s:
        event = s.scalars(select(AuditEvent).where(AuditEvent.action == "organization.create")).one()
        assert (event.tenant_id, str(event.target_id), event.target_name) == (user.tenant_id, new_id, "Harbor")
    me = _choose(client, new_id).json()
    assert (me["tenant_name"], me["role"]) == ("Harbor", "ADMIN")
    # It starts empty but for its maker.
    assert [u["email"] for u in client.get("/users").json()] == [user.email]
    assert client.get("/pipelines").json() == []


def test_an_organization_s_name_is_unique_across_the_deployment_whatever_its_case(client, user, other):
    login(client, user)
    r = client.post("/organizations", json={"name": "HARBOR"})
    assert (r.status_code, r.json()["detail"]) == (409, "An organization named HARBOR already exists")
    assert client.patch("/organization", json={"name": "Harbor"}).status_code == 409
    # Its own name in another case is a rename, not a clash.
    assert client.patch("/organization", json={"name": "ACME"}).status_code == 200


def test_a_member_cannot_create_an_organization_and_a_key_never_can(client, member):
    from ferryman.permissions import KEY_GRANTABLE

    login(client, member)
    assert client.post("/organizations", json={"name": "mine"}).status_code == 403
    assert "organization:create" not in KEY_GRANTABLE
