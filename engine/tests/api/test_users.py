import uuid

import pytest
from sqlalchemy.orm import Session
from tests.api.conftest import login

from ferryman.api.security import hash_password
from ferryman.db.models.tenant import Tenant
from ferryman.db.models.user import User
from ferryman.enums import UserRole


def test_admin_routes_require_auth(client):
    assert client.get("/users").status_code == 401
    assert client.post("/users", json={}).status_code == 401


def test_members_are_forbidden_from_every_admin_route(client, member, user):
    login(client, member)
    assert client.get("/users").status_code == 403
    assert (
        client.post("/users", json={"email": "x@y.com", "password": "password-1", "role": "MEMBER"}).status_code == 403
    )
    assert client.patch(f"/users/{user.id}", json={"password": "new-password"}).status_code == 403
    assert client.delete(f"/users/{user.id}").status_code == 403


def test_me_reports_the_role(client, user):
    login(client, user)
    assert client.get("/me").json()["role"] == "ADMIN"


def test_admin_lists_only_their_own_tenant(client, user, member, api_engine):
    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.flush()
        s.add(
            User(
                id=uuid.uuid4(),
                tenant_id=other.id,
                email="elsewhere@x.com",
                password_hash=hash_password("pw"),
                role=UserRole.ADMIN,
            )
        )
        s.commit()

    login(client, user)
    emails = [u["email"] for u in client.get("/users").json()]
    assert set(emails) == {"a@b.com", "member@b.com"}


def test_create_user_can_then_log_in(client, user):
    login(client, user)
    created = client.post("/users", json={"email": "new@b.com", "password": "s3cret-pass", "role": "MEMBER"})
    assert created.status_code == 201
    assert created.json()["role"] == "MEMBER"

    client.post("/auth/logout")
    assert client.post("/auth/login", json={"email": "new@b.com", "password": "s3cret-pass"}).status_code == 200


def test_create_duplicate_email_conflicts(client, user):
    login(client, user)
    assert (
        client.post("/users", json={"email": "a@b.com", "password": "password-1", "role": "MEMBER"}).status_code == 409
    )


def test_an_email_is_stored_trimmed_and_lowercase_so_case_makes_no_second_user(client, user):
    login(client, user)
    created = client.post("/users", json={"email": " New.Person@B.com ", "password": "password-1", "role": "MEMBER"})
    assert created.status_code == 201, created.text
    assert created.json()["email"] == "new.person@b.com"
    assert (
        client.post(
            "/users", json={"email": "new.person@b.com", "password": "password-1", "role": "MEMBER"}
        ).status_code
        == 409
    )
    assert (
        client.post("/users", json={"email": "A@B.COM", "password": "password-1", "role": "MEMBER"}).status_code == 409
    )


def test_an_admin_resets_a_password_and_sets_a_role(client, user, member):
    login(client, user)
    res = client.patch(f"/users/{member.id}", json={"password": "new-password"})
    assert res.status_code == 200
    res = client.put(f"/users/{member.id}/role", json={"role": "ADMIN"})
    assert res.status_code == 200
    assert res.json()["role"] == "ADMIN" and res.json()["role_name"] == "Admin"

    client.post("/auth/logout")
    assert client.post("/auth/login", json={"email": member.email, "password": "new-password"}).status_code == 200


def test_an_unknown_role_is_refused(client, user, member):
    login(client, user)
    assert client.put(f"/users/{member.id}/role", json={"role": "SUPERUSER"}).status_code == 400
    assert (
        client.post("/users", json={"email": "x@b.com", "password": "password-1", "role": "SUPERUSER"}).status_code
        == 400
    )


def test_cannot_change_your_own_role(client, user, member):
    login(client, user)
    res = client.put(f"/users/{user.id}/role", json={"role": "MEMBER"})
    assert res.status_code == 409
    assert "own role" in res.json()["detail"].lower()


def test_an_admin_cannot_reset_their_own_password_without_the_current_one(client, user):
    login(client, user)
    r = client.patch(f"/users/{user.id}", json={"password": "a-new-password"})
    assert r.status_code == 409
    assert "Change password" in r.json()["detail"]


def test_cannot_delete_yourself(client, user, member):
    login(client, user)
    res = client.delete(f"/users/{user.id}")
    assert res.status_code == 409
    assert "yourself" in res.json()["detail"].lower()


def test_at_least_one_admin_always_remains(client, user, member):
    # The self-guards and the not-more-powerful rule make a dedicated "last admin" check
    # unnecessary: whoever acts holds everything the target holds and cannot demote or delete
    # themselves, so any operation on another user leaves someone with that power.
    login(client, user)

    # Promote, then demote another user: the actor stays an admin throughout.
    assert client.put(f"/users/{member.id}/role", json={"role": "ADMIN"}).status_code == 200
    assert client.put(f"/users/{member.id}/role", json={"role": "MEMBER"}).status_code == 200
    assert client.delete(f"/users/{member.id}").status_code == 204

    # The actor is now the sole admin and cannot remove itself by either route.
    assert client.put(f"/users/{user.id}/role", json={"role": "MEMBER"}).status_code == 409
    assert client.delete(f"/users/{user.id}").status_code == 409

    # So an admin still exists.
    assert [u["role"] for u in client.get("/users").json()] == ["ADMIN"]


def test_patch_and_delete_are_tenant_scoped(client, user, api_engine):
    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other2")
        s.add(other)
        s.flush()
        outsider = User(
            id=uuid.uuid4(),
            tenant_id=other.id,
            email="outsider@x.com",
            password_hash=hash_password("pw"),
            role=UserRole.MEMBER,
        )
        s.add(outsider)
        s.commit()
        outsider_id = outsider.id

    login(client, user)
    assert client.patch(f"/users/{outsider_id}", json={"password": "new-password"}).status_code == 404
    assert client.put(f"/users/{outsider_id}/role", json={"role": "ADMIN"}).status_code == 404
    assert client.delete(f"/users/{outsider_id}").status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"email": "", "password": "password-1"},
        {"email": "not-an-email", "password": "password-1"},
        {"email": "ok@b.com", "password": ""},
        {"email": "ok@b.com", "password": "short"},
    ],
)
def test_create_user_rejects_an_unusable_email_or_password(client, user, body):
    # L-10: an empty email and password were accepted (201).
    login(client, user)
    assert client.post("/users", json={**body, "role": "MEMBER"}).status_code == 422


@pytest.mark.parametrize("password", ["", "short"])
def test_password_reset_rejects_an_unusable_password(client, user, member, password):
    # L-10: "" was silently ignored with a 200, so the admin believed it was reset.
    login(client, user)
    assert client.patch(f"/users/{member.id}", json={"password": password}).status_code == 422


def test_an_admin_reset_ends_a_session_a_password_change_made_meanwhile(client, user, member, api_engine, mocker):
    # The reset counts the version up in the database, so a change that committed between its
    # read and its write can't land on the same version and keep its session.
    import sqlalchemy as sa

    import ferryman.api.users as users_svc
    from ferryman.api.security import hash_password as real_hash

    def change_meanwhile(password):
        with Session(api_engine) as s:
            s.execute(sa.update(User).where(User.id == member.id).values(session_version=User.session_version + 1))
            s.commit()
        return real_hash(password)

    login(client, user)
    mocker.patch.object(users_svc, "hash_password", side_effect=change_meanwhile)
    assert client.patch(f"/users/{member.id}", json={"password": "a-new-password"}).status_code == 200
    with Session(api_engine) as s:
        assert s.get(User, member.id).session_version == 2
