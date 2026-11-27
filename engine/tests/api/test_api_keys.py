import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from prometheus_client import REGISTRY
from sqlalchemy.orm import Session
from tests.api.conftest import login, new_user
from tests.api.test_runs import _seed_pipeline_only

from ferryman.api import api_keys
from ferryman.api.security import hash_password
from ferryman.db.models.api_key import ApiKey
from ferryman.db.models.audit import AuditEvent
from ferryman.db.models.membership import Membership
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.role import Role
from ferryman.db.models.user import User


def _create(client, **over):
    body = {"name": "ci", "permissions": ["pipelines:view", "runs:view"], **over}
    return client.post("/api-keys", json=body)


def _key(client, user, **over):
    login(client, user)
    r = _create(client, **over)
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture
def bare_client(new_client):
    # No session cookie and no CSRF header: only what the key itself provides.
    return new_client(csrf=False)


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def test_the_key_is_returned_once_and_only_its_hash_is_stored(client, user, api_engine):
    created = _key(client, user)
    token = created["token"]
    assert token.startswith("drk_") and len(token) == 47
    assert created["prefix"] == token[:12]
    listed = client.get("/api-keys")
    assert token not in listed.text and "token" not in listed.json()[0]
    with Session(api_engine) as s:
        row = s.get(ApiKey, uuid.UUID(created["id"]))
        assert row.secret_hash == hashlib.sha256(token.encode()).hexdigest()
        assert token not in str([getattr(row, c.key) for c in ApiKey.__table__.columns])


def test_a_key_reaches_what_it_holds_without_a_session_or_csrf_header(client, bare_client, user):
    token = _key(client, user)["token"]
    assert bare_client.get("/pipelines", headers=_bearer(token)).status_code == 200
    assert bare_client.get("/catalog/options", headers=_bearer(token)).status_code == 200


def test_a_key_is_refused_what_it_does_not_hold(client, bare_client, user):
    token = _key(client, user)["token"]
    r = bare_client.post(f"/pipelines/{uuid.uuid4()}/pause", headers=_bearer(token))
    assert r.status_code == 403
    assert "pipelines:operate" in r.json()["detail"]


def test_a_key_needs_no_csrf_header_to_change_state(client, bare_client, user, api_engine):
    token = _key(client, user, permissions=["pipelines:view", "pipelines:operate", "runs:view"])["token"]
    pid = _seed_pipeline_only(api_engine, user.tenant_id)
    r = bare_client.post(f"/pipelines/{pid}/runs", headers=_bearer(token))
    assert r.status_code == 201


def test_a_request_without_a_key_still_needs_the_csrf_header(bare_client):
    assert bare_client.post(f"/pipelines/{uuid.uuid4()}/pause").status_code == 403


def test_the_key_alone_decides_even_with_a_session_cookie(bare_client, user, api_engine):
    r = bare_client.post(
        "/auth/login",
        json={"email": user.email, "password": user.password},
        headers={"X-Requested-With": "1"},
    )
    assert r.status_code == 200
    pid = _seed_pipeline_only(api_engine, user.tenant_id)
    bad = {"Authorization": "Bearer drk_not-a-real-key"}
    r = bare_client.get("/pipelines", headers=bad)
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == "Bearer"
    # A key header skips the CSRF check, so a bad key must never fall back to the cookie:
    # otherwise a junk key would carry a cross-site request on the admin's session.
    r = bare_client.post(f"/pipelines/{pid}/runs", headers=bad)
    assert r.status_code == 401
    with Session(api_engine) as s:
        assert s.scalars(sa.select(PipelineRun)).all() == []


@pytest.mark.parametrize("header", ["Basic dXNlcjpwdw==", "Bearer", "Bearer   ", "drk_abc", "", "Bearer eyJhbGc.x.y"])
def test_a_header_that_is_not_a_key_signs_nobody_in(bare_client, header):
    r = bare_client.get("/pipelines", headers={"Authorization": header})
    assert (r.status_code, r.json()["detail"]) == (401, "Not authenticated")


def _session(bare_client, user):
    r = bare_client.post(
        "/auth/login",
        json={"email": user.email, "password": user.password},
        headers={"X-Requested-With": "1"},
    )
    assert r.status_code == 200


@pytest.mark.parametrize("header", ["Basic dXNlcjpwdw==", "Bearer eyJhbGciOiJSUzI1NiJ9.x.y"])
def test_a_login_proxy_s_authorization_header_leaves_the_session_in_charge(bare_client, user, header):
    # A Basic-auth proxy (the browser re-sends the header on every request) or an SSO proxy
    # (its JWT forwarded upstream) put an Authorization header on every request the SPA makes;
    # read as a key, every one was refused and nobody could use the app.
    _session(bare_client, user)
    assert bare_client.get("/pipelines", headers={"Authorization": header}).status_code == 200
    assert bare_client.get("/me", headers={"Authorization": header}).status_code == 200


def test_a_cross_site_post_carrying_basic_credentials_still_needs_the_csrf_header(bare_client, user, api_engine):
    # Browsers attach cached Basic credentials to cross-site form posts, so a Basic header must
    # not skip the CSRF check now that it falls back to the session.
    _session(bare_client, user)
    pid = _seed_pipeline_only(api_engine, user.tenant_id)
    r = bare_client.post(f"/pipelines/{pid}/runs", headers={"Authorization": "Basic dXNlcjpwdw=="})
    assert r.status_code == 403
    assert "X-Requested-With" in r.json()["detail"]
    with Session(api_engine) as s:
        assert s.scalars(sa.select(PipelineRun)).all() == []


def test_an_expired_key_is_refused_and_says_so(client, bare_client, user, api_engine):
    created = _key(client, user)
    with Session(api_engine) as s:
        s.get(ApiKey, uuid.UUID(created["id"])).expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        s.commit()
    r = bare_client.get("/pipelines", headers=_bearer(created["token"]))
    assert (r.status_code, r.json()["detail"]) == (401, "This API key has expired")
    assert client.get("/api-keys").json()[0]["expired"] is True


def test_a_revoked_key_stops_working_at_once(client, bare_client, user):
    created = _key(client, user)
    assert client.delete(f"/api-keys/{created['id']}").status_code == 204
    r = bare_client.get("/pipelines", headers=_bearer(created["token"]))
    assert (r.status_code, r.json()["detail"]) == (401, "Invalid API key")
    assert client.get("/api-keys").json() == []


def test_a_key_has_no_profile(client, bare_client, user):
    token = _key(client, user)["token"]
    r = bare_client.get("/me", headers=_bearer(token))
    assert r.status_code == 403
    assert "no profile" in r.json()["detail"]
    r = bare_client.put(
        "/me/password", headers=_bearer(token), json={"current_password": "pw", "new_password": "a-new-password"}
    )
    assert r.status_code == 403
    assert bare_client.patch("/me", headers=_bearer(token), json={"theme": "LIGHT"}).status_code == 403


@pytest.mark.parametrize("never", ["users:view", "roles:view", "api_keys:view"])
def test_a_key_can_never_be_given_identity_permissions(client, user, never):
    login(client, user)
    r = _create(client, permissions=["pipelines:view", "runs:view", never])
    assert r.status_code == 400
    assert never in r.json()["detail"]


def test_a_key_tampered_to_hold_identity_permissions_still_cannot_use_them(client, bare_client, user, api_engine):
    created = _key(client, user)
    with Session(api_engine) as s:
        s.get(ApiKey, uuid.UUID(created["id"])).permissions = ["users:view", "api_keys:create", "api_keys:view"]
        s.commit()
    assert bare_client.get("/users", headers=_bearer(created["token"])).status_code == 403
    assert (
        bare_client.post(
            "/api-keys", headers=_bearer(created["token"]), json={"name": "x", "permissions": ["runs:view"]}
        ).status_code
        == 403
    )


def test_a_key_must_hold_what_its_permissions_need(client, user):
    login(client, user)
    r = _create(client, permissions=["pipelines:operate"])
    assert r.status_code == 400
    assert "pipelines:operate requires pipelines:view" in r.json()["detail"]


def test_a_key_needs_a_permission(client, user):
    login(client, user)
    assert _create(client, permissions=[]).status_code == 400


def test_nobody_gives_a_key_more_than_they_hold(client, user, api_engine):
    with Session(api_engine) as s:
        role = Role(
            id=uuid.uuid4(),
            tenant_id=user.tenant_id,
            name="key-maker",
            permissions=["api_keys:view", "api_keys:create", "pipelines:view", "runs:view"],
        )
        s.add(role)
        s.flush()
        new_user(
            s,
            tenant_id=user.tenant_id,
            email="maker@b.com",
            password_hash=hash_password("pw"),
            role=str(role.id),
        )
        s.commit()
    login(client, SimpleNamespace(email="maker@b.com", password="pw"))
    assert _create(client).status_code == 201
    r = _create(client, name="wider", permissions=["pipelines:view", "pipelines:delete", "runs:view"])
    assert r.status_code == 403
    assert "pipelines:delete" in r.json()["detail"]


@pytest.mark.parametrize("days", [0, 366, "90"])
def test_expiry_is_one_day_to_a_year(client, user, days):
    login(client, user)
    assert _create(client, expires_in_days=days).status_code == 422


def test_expiry_defaults_to_ninety_days(client, user):
    created = _key(client, user)
    expires = datetime.fromisoformat(created["expires_at"])
    made = datetime.fromisoformat(created["created_at"])
    assert expires - made == timedelta(days=90)


@pytest.mark.parametrize("name", ["", "   ", "x" * 101])
def test_a_name_is_1_to_100_characters_once_trimmed(client, user, name):
    login(client, user)
    assert _create(client, name=name).status_code == 422
    assert _key(client, user, name="  ci  ")["name"] == "ci"


def test_a_name_is_used_once_per_tenant_and_the_refusal_points_at_rotation(client, user):
    _key(client, user)
    r = _create(client)
    assert r.status_code == 409
    assert "Rotate it" in r.json()["detail"]


def test_rotating_keeps_the_key_and_its_name_and_swaps_the_secret(client, bare_client, user, api_engine):
    created = _key(client, user)
    with Session(api_engine) as s:
        row = s.get(ApiKey, uuid.UUID(created["id"]))
        row.expires_at = datetime.now(timezone.utc) - timedelta(days=1)
        row.expiry_alerted_at = datetime.now(timezone.utc) - timedelta(days=15)
        s.commit()
    r = client.post(f"/api-keys/{created['id']}/rotate", json={"expires_in_days": 30})
    assert r.status_code == 200
    rotated = r.json()
    assert (rotated["id"], rotated["name"], rotated["permissions"]) == (
        created["id"],
        created["name"],
        created["permissions"],
    )
    assert rotated["token"] != created["token"] and rotated["prefix"] == rotated["token"][:12]
    assert rotated["expired"] is False
    made = datetime.fromisoformat(rotated["created_at"])
    assert datetime.fromisoformat(rotated["expires_at"]) - made == timedelta(days=30)
    assert bare_client.get("/pipelines", headers=_bearer(created["token"])).status_code == 401
    assert bare_client.get("/pipelines", headers=_bearer(rotated["token"])).status_code == 200
    with Session(api_engine) as s:
        assert s.get(ApiKey, uuid.UUID(created["id"])).expiry_alerted_at is None
        assert s.scalar(sa.select(AuditEvent.target_name).where(AuditEvent.action == "api_key.rotate")) == "ci"


def test_whoever_rotates_becomes_the_creator_and_must_hold_what_the_key_holds(client, user, api_engine):
    created = _key(client, user, permissions=["pipelines:view", "pipelines:delete", "runs:view"])
    with Session(api_engine) as s:
        role = Role(
            id=uuid.uuid4(),
            tenant_id=user.tenant_id,
            name="rotator",
            permissions=["api_keys:view", "api_keys:create", "pipelines:view", "runs:view"],
        )
        s.add(role)
        s.flush()
        new_user(
            s,
            tenant_id=user.tenant_id,
            email="rot@b.com",
            password_hash=hash_password("pw"),
            role=str(role.id),
        )
        s.commit()
    client.post("/auth/logout")
    login(client, SimpleNamespace(email="rot@b.com", password="pw"))
    r = client.post(f"/api-keys/{created['id']}/rotate", json={})
    assert r.status_code == 403
    assert "pipelines:delete" in r.json()["detail"]
    narrow = _create(client, name="narrow").json()
    client.post("/auth/logout")
    login(client, user)
    assert client.post(f"/api-keys/{narrow['id']}/rotate", json={}).json()["created_by"] == user.email


def test_another_tenant_s_key_cannot_be_rotated(client, user, api_engine):
    from ferryman.db.models.tenant import Tenant

    created = _key(client, user)
    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.flush()
        s.get(ApiKey, uuid.UUID(created["id"])).tenant_id = other.id
        s.commit()
    assert client.post(f"/api-keys/{created['id']}/rotate", json={}).status_code == 404


def test_the_list_says_who_made_each_key_by_id_too(client, user):
    _key(client, user)
    assert client.get("/api-keys").json()[0]["created_by_id"] == str(user.id)


def test_a_member_cannot_see_or_make_keys(client, member):
    login(client, member)
    assert client.get("/api-keys").status_code == 403
    assert _create(client).status_code == 403


def test_another_tenant_s_key_is_invisible_and_a_404(client, user, api_engine):
    created = _key(client, user)
    with Session(api_engine) as s:
        from ferryman.db.models.tenant import Tenant

        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.flush()
        s.get(ApiKey, uuid.UUID(created["id"])).tenant_id = other.id
        s.commit()
    assert client.get("/api-keys").json() == []
    assert client.delete(f"/api-keys/{created['id']}").status_code == 404


def test_a_key_outlives_the_user_who_made_it(client, bare_client, user, api_engine):
    created = _key(client, user)
    with Session(api_engine) as s:
        s.execute(sa.delete(Membership).where(Membership.user_id == user.id))
        s.delete(s.get(User, user.id))
        s.commit()
    assert bare_client.get("/pipelines", headers=_bearer(created["token"])).status_code == 200


def test_what_a_key_does_is_audited_under_its_own_name(client, bare_client, user, api_engine):
    created = _key(client, user, permissions=["pipelines:view", "pipelines:operate", "runs:view"])
    pid = _seed_pipeline_only(api_engine, user.tenant_id)
    bare_client.post(f"/pipelines/{pid}/runs", headers=_bearer(created["token"]))
    client.delete(f"/api-keys/{created['id']}")
    with Session(api_engine) as s:
        events = s.execute(
            sa.select(AuditEvent.action, AuditEvent.actor_kind, AuditEvent.actor_name, AuditEvent.detail).order_by(
                AuditEvent.created_at
            )
        ).all()
    by_action = {a: (kind, name, detail) for a, kind, name, detail in events}
    assert by_action["api_key.create"][:2] == ("user", user.email)
    assert by_action["api_key.create"][2]["permissions"] == ["pipelines:operate", "pipelines:view", "runs:view"]
    assert by_action["run.trigger"][:2] == ("api_key", "ci")
    assert by_action["api_key.revoke"][:2] == ("user", user.email)
    assert created["token"] not in str(events)


def test_the_audit_page_names_the_actor_s_kind(client, user):
    login(client, user)
    (event,) = client.get("/audit", params={"action": "auth.login"}).json()["items"]
    assert (event["actor_kind"], event["actor_name"]) == ("user", user.email)


def test_no_response_echoes_the_key(client, bare_client, user):
    token = _key(
        client,
        user,
        permissions=["pipelines:view", "pipelines:create", "connections:view", "connections:use", "runs:view"],
    )["token"]
    for r in (
        bare_client.post("/pipelines", headers=_bearer(token), json={"name": 1}),
        bare_client.get("/users", headers=_bearer(token)),
        bare_client.get("/pipelines", headers={"Authorization": f"Bearer {token}x"}),
    ):
        assert token not in r.text


def test_last_used_is_written_at_most_once_a_minute(client, user, api_engine):
    created = _key(client, user)
    t0 = datetime(2026, 10, 24, 12, 0, tzinfo=timezone.utc)
    token = created["token"]

    def last_used():
        with Session(api_engine) as s:
            value = s.get(ApiKey, uuid.UUID(created["id"])).last_used_at
            return value.replace(tzinfo=timezone.utc) if value else None

    with Session(api_engine) as s:
        s.get(ApiKey, uuid.UUID(created["id"])).expires_at = t0 + timedelta(days=1)
        s.commit()
        api_keys.authenticate(s, token, now=t0)
    assert last_used() == t0
    with Session(api_engine) as s:
        api_keys.authenticate(s, token, now=t0 + timedelta(seconds=59))
    assert last_used() == t0
    with Session(api_engine) as s:
        api_keys.authenticate(s, token, now=t0 + timedelta(seconds=61))
    assert last_used() == t0 + timedelta(seconds=61)


def test_key_authentication_is_counted_by_outcome(client, bare_client, user, api_engine):
    def count(outcome):
        return REGISTRY.get_sample_value("ferryman_api_key_auth_total", {"outcome": outcome}) or 0.0

    created = _key(client, user)
    before = {o: count(o) for o in ("ok", "unknown", "expired")}
    bare_client.get("/pipelines", headers=_bearer(created["token"]))
    bare_client.get("/pipelines", headers=_bearer("drk_nope"))
    with Session(api_engine) as s:
        s.get(ApiKey, uuid.UUID(created["id"])).expires_at = datetime.now(timezone.utc) - timedelta(days=1)
        s.commit()
    bare_client.get("/pipelines", headers=_bearer(created["token"]))
    assert {o: count(o) - before[o] for o in before} == {"ok": 1, "unknown": 1, "expired": 1}


def test_a_key_over_its_rate_limit_is_told_when_to_retry(client, bare_client, user):
    from ferryman.api.throttle import KeyRateLimit

    def count(outcome):
        return REGISTRY.get_sample_value("ferryman_api_key_auth_total", {"outcome": outcome}) or 0.0

    created = _key(client, user)
    other = _create(client, name="other").json()
    bare_client.app.state.key_rate_limit = KeyRateLimit(per_minute=2)
    before = count("throttled")
    assert [bare_client.get("/pipelines", headers=_bearer(created["token"])).status_code for _ in range(2)] == [
        200,
        200,
    ]
    r = bare_client.get("/pipelines", headers=_bearer(created["token"]))
    assert r.status_code == 429
    assert 1 <= int(r.headers["Retry-After"]) <= 60
    assert "Try again in" in r.json()["detail"]
    assert count("throttled") - before == 1
    assert bare_client.get("/pipelines", headers=_bearer(other["token"])).status_code == 200


def test_the_form_lists_only_what_a_key_may_hold(client, user):
    login(client, user)
    offered = {p["permission"] for p in client.get("/api-keys/permissions").json()}
    assert "pipelines:view" in offered
    assert not offered & {"users:view", "roles:view", "api_keys:view"}
