import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from tests.api.conftest import login, new_user
from tests.api.test_pipelines import _connections, _payload

from ferryman.api.security import hash_password
from ferryman.db.models.audit import AuditEvent
from ferryman.db.models.tenant import Tenant
from ferryman.enums import UserRole


def _events(client, **params):
    r = client.get("/audit", params=params)
    assert r.status_code == 200, r.text
    return r.json()["items"]


def _actions(client, **params):
    return [e["action"] for e in _events(client, **params)]


def test_the_audit_log_needs_a_login(client):
    assert client.get("/audit").status_code == 401


def test_a_member_cannot_read_the_audit_log(client, member):
    login(client, member)
    r = client.get("/audit")
    assert r.status_code == 403
    assert "audit:view" in r.json()["detail"]


def test_signing_in_is_recorded(client, user):
    login(client, user)
    [event] = [e for e in _events(client) if e["action"] == "auth.login"]
    assert event["actor_name"] == user.email
    assert event["target_type"] == "user"


def test_creating_a_connection_records_who_what_and_the_name(client, user):
    login(client, user)
    _connections(client)
    created = [e for e in _events(client) if e["action"] == "connection.create"]
    assert {e["target_name"] for e in created} == {"s", "d"}
    assert all(e["actor_name"] == user.email and e["target_id"] for e in created)


def test_a_connection_update_records_field_names_never_values(client, user):
    login(client, user)
    s, _ = _connections(client)
    client.patch(
        f"/connections/{s}",
        json={"name": "renamed", "config": {"host": "h", "dbname": "d", "user": "u", "password": "hunter2-new"}},
    )
    [event] = [e for e in _events(client) if e["action"] == "connection.update"]
    assert event["target_name"] == "renamed"
    assert sorted(event["detail"]["fields"]) == ["config", "name"]
    assert "hunter2" not in str(_events(client))


def test_every_pipeline_change_is_recorded_under_its_own_action(client, user):
    login(client, user)
    s, d = _connections(client)
    p = client.post("/pipelines", json=_payload(s, d)).json()
    client.patch(f"/pipelines/{p['id']}", json={"description": "x"})
    client.post(f"/pipelines/{p['id']}/pause")
    client.post(f"/pipelines/{p['id']}/resume")
    client.post(f"/pipelines/{p['id']}/disable")
    client.post(f"/pipelines/{p['id']}/enable")
    client.post(f"/pipelines/{p['id']}/runs")

    actions = _actions(client)

    for expected in (
        "pipeline.create",
        "pipeline.update",
        "pipeline.pause",
        "pipeline.resume",
        "pipeline.disable",
        "pipeline.enable",
        "run.trigger",
    ):
        assert expected in actions, expected


def test_a_deleted_pipeline_is_still_named_in_the_log(client, user, mocker):
    login(client, user)
    s, d = _connections(client)
    p = client.post("/pipelines", json=_payload(s, d, name="orders-copy")).json()
    mocker.patch("ferryman.api.pipelines.get_registry", create=True)
    assert client.delete(f"/pipelines/{p['id']}").status_code in (200, 204)

    [event] = [e for e in _events(client) if e["action"] == "pipeline.delete"]

    assert event["target_name"] == "orders-copy"
    assert event["target_id"] == p["id"]
    assert client.get(f"/pipelines/{p['id']}").status_code == 404


def test_a_refused_request_records_nothing(client, member, api_engine):
    login(client, member)
    assert client.delete(f"/pipelines/{uuid.uuid4()}").status_code == 403
    assert client.post("/connections", json={}).status_code == 403

    with Session(api_engine) as s:
        actions = [e.action for e in s.scalars(select(AuditEvent))]
    assert [a for a in actions if a != "auth.login"] == []


def test_a_request_that_failed_records_nothing(client, user):
    login(client, user)
    assert client.delete(f"/pipelines/{uuid.uuid4()}").status_code == 404
    assert client.post(f"/pipelines/{uuid.uuid4()}/pause").status_code == 404
    assert "pipeline.delete" not in _actions(client)
    assert "pipeline.pause" not in _actions(client)


def test_user_management_is_recorded(client, user):
    login(client, user)
    created = client.post("/users", json={"email": "new@b.com", "password": "s3cret-pass", "role": "MEMBER"}).json()
    client.put(f"/users/{created['id']}/role", json={"role": "ADMIN"})
    client.delete(f"/users/{created['id']}")

    events = {e["action"]: e for e in _events(client) if e["action"].startswith("user.")}

    assert events["user.create"]["target_name"] == "new@b.com"
    assert events["user.set_role"]["detail"] == {"role": "Admin"}
    assert events["user.delete"]["target_name"] == "new@b.com"
    assert "s3cret" not in str(_events(client))


def test_the_log_outlives_the_actor_and_the_target(client, user, new_client):
    login(client, user)
    client.post("/users", json={"email": "gone@b.com", "password": "s3cret-pass", "role": "ADMIN"})
    leaver = new_client()
    leaver.post("/auth/login", json={"email": "gone@b.com", "password": "s3cret-pass"})
    leaver.post(
        "/connections",
        json={
            "name": "made-by-leaver",
            "roles": ["source"],
            "connector": "postgres",
            "config": {"host": "h", "dbname": "d", "user": "u", "password": "p"},
        },
    )
    gone_id = next(u["id"] for u in client.get("/users").json() if u["email"] == "gone@b.com")

    assert client.delete(f"/users/{gone_id}").status_code == 204

    made = [e for e in _events(client) if e["target_name"] == "made-by-leaver"]
    assert [e["actor_name"] for e in made] == ["gone@b.com"]


def test_the_newest_event_comes_first_and_paging_works(client, user):
    login(client, user)
    for i in range(5):
        client.post(
            "/connections",
            json={
                "name": f"c{i}",
                "roles": ["source"],
                "connector": "postgres",
                "config": {"host": "h", "dbname": "d", "user": "u", "password": "p"},
            },
        )

    names = [e["target_name"] for e in _events(client) if e["action"] == "connection.create"]
    assert names == ["c4", "c3", "c2", "c1", "c0"]

    page = _events(client, limit=2, offset=1)
    assert len(page) == 2
    assert [e["id"] for e in page] == [e["id"] for e in _events(client)[1:3]]


def test_the_action_filter_matches_a_prefix(client, user):
    login(client, user)
    s, d = _connections(client)
    client.post("/pipelines", json=_payload(s, d))

    assert set(_actions(client, action="connection.")) == {"connection.create"}
    assert set(_actions(client, action="pipeline.create")) == {"pipeline.create"}


@pytest.mark.parametrize("filter", ["action", "who"])
def test_a_filter_holding_a_nul_is_refused(client, user, filter):
    # Postgres refuses a NUL in a string, which was a 500; SQLite takes one.
    login(client, user)
    assert client.get("/audit", params={filter: "a\x00b"}).status_code == 422


def test_the_log_filters_by_who_acted_and_by_when(client, user, api_engine):
    # #290: "what did this person change last week" could not be asked.
    from datetime import datetime, timedelta, timezone

    login(client, user)
    s, d = _connections(client)
    client.post("/pipelines", json=_payload(s, d))
    now = datetime.now(timezone.utc)
    with Session(api_engine) as db:
        old = db.scalars(select(AuditEvent).where(AuditEvent.action == "pipeline.create")).one()
        old.created_at = now - timedelta(days=10)
        old.actor_name = "Robot_100%@ci.example"
        db.commit()

    assert _actions(client, who="ROBOT") == ["pipeline.create"]
    assert "pipeline.create" not in _actions(client, who=user.email[:4])
    # A wildcard typed is itself.
    assert _actions(client, who="100%") == ["pipeline.create"]
    assert _actions(client, who="R_bot") == []
    week_ago = (now - timedelta(days=7)).isoformat()
    assert _actions(client, until=week_ago) == ["pipeline.create"]
    assert "pipeline.create" not in _actions(client, since=week_ago)
    assert _actions(client, since=(now - timedelta(days=11)).isoformat(), until=week_ago) == ["pipeline.create"]
    assert client.get("/audit", params={"since": "last week"}).status_code == 422
    assert client.get("/audit", params={"who": "x" * 321}).status_code == 422


def test_an_event_says_whether_its_target_is_still_there(client, user, mocker):
    # #290: the target becomes a link, which must not open "not found" for a deleted pipeline.
    login(client, user)
    s, d = _connections(client)
    client.post("/pipelines", json=_payload(s, d, name="kept")).json()
    gone = client.post("/pipelines", json=_payload(s, d, name="gone", stream="other")).json()
    mocker.patch("ferryman.api.pipelines.get_registry", create=True)
    assert client.delete(f"/pipelines/{gone['id']}").status_code in (200, 204)

    exists = {(e["action"], e["target_name"]): e["target_exists"] for e in _events(client)}

    assert exists[("pipeline.create", "kept")] is True
    assert exists[("pipeline.create", "gone")] is False
    assert exists[("pipeline.delete", "gone")] is False
    assert exists[("connection.create", "s")] is True
    # A kind of target with no page of its own says nothing either way.
    assert [e["target_exists"] for e in _events(client, action="auth.")] == [None]


def test_a_runs_event_is_named_for_its_pipeline_and_found_by_that_name(client, user, mocker):
    # A run has no name, and its id means nothing on screen: the event keeps its pipeline's.
    login(client, user)
    s, d = _connections(client)
    kept = client.post("/pipelines", json=_payload(s, d, name="orders_daily")).json()
    gone = client.post("/pipelines", json=_payload(s, d, name="Refunds_100%", stream="other")).json()
    for p in (kept, gone):
        run = client.post(f"/pipelines/{p['id']}/runs")
        assert run.status_code == 201, run.text
        assert client.post(f"/runs/{run.json()['id']}/cancel").status_code == 200
    mocker.patch("ferryman.api.pipelines.get_registry", create=True)
    assert client.delete(f"/pipelines/{gone['id']}").status_code in (200, 204)

    runs = {(e["action"], e["target_name"]): e for e in _events(client, action="run.")}

    assert set(runs) == {
        ("run.trigger", "orders_daily"),
        ("run.cancel", "orders_daily"),
        ("run.trigger", "Refunds_100%"),
        ("run.cancel", "Refunds_100%"),
    }
    # The link a run's event gets is its pipeline's page, so that is what must still be there.
    assert runs[("run.cancel", "orders_daily")]["target_exists"] is True
    assert runs[("run.cancel", "orders_daily")]["detail"] == {"pipeline_id": kept["id"]}
    assert runs[("run.trigger", "Refunds_100%")]["target_exists"] is False

    assert sorted(_actions(client, target="ORDERS_d")) == ["pipeline.create", "run.cancel", "run.trigger"]
    # A deleted pipeline's events are still found by the name they kept, and a wildcard typed is itself.
    assert sorted(_actions(client, target="100%")) == [
        "pipeline.create",
        "pipeline.delete",
        "run.cancel",
        "run.trigger",
    ]
    assert _actions(client, target="orders_d", action="run.cancel") == ["run.cancel"]
    assert _actions(client, target="o_ders") == []
    assert client.get("/audit", params={"target": "x" * 321}).status_code == 422


def test_a_name_that_cannot_be_read_never_fails_the_action_it_follows(client, user, mocker):
    # Review of #601: the name is read after the run was queued, outside `record`'s own guard.
    login(client, user)
    s, d = _connections(client)
    p = client.post("/pipelines", json=_payload(s, d)).json()
    log = mocker.patch("ferryman.api.audit.log")
    mocker.patch("ferryman.api.audit.select", side_effect=RuntimeError("the database went away"))

    run = client.post(f"/pipelines/{p['id']}/runs")

    assert run.status_code == 201, run.text
    log.exception.assert_called_once()
    mocker.stopall()
    [event] = _events(client, action="run.trigger")
    assert (event["target_id"], event["target_name"]) == (run.json()["id"], None)


def test_an_event_with_no_page_to_open_says_nothing_of_one(client, user, api_engine):
    # A run's event recorded with no pipeline id, or one that is no id, asks the database nothing.
    login(client, user)
    with Session(api_engine) as db:
        tenant_id = db.scalars(select(AuditEvent.tenant_id)).first()
        for detail in (None, {"pipeline_id": "not-an-id"}, {"pipeline_id": 7}):
            db.add(
                AuditEvent(
                    tenant_id=tenant_id,
                    actor_name="a@b.c",
                    action="run.trigger",
                    target_type="run",
                    target_id=str(uuid.uuid4()),
                    detail=detail,
                )
            )
        db.commit()

    said = sorted(str(e["target_exists"]) for e in _events(client, action="run."))

    assert said == ["False", "None", "None"]


def test_an_event_says_whether_the_caller_may_use_its_connection(client, user, new_client, api_engine):
    # Review of #364: someone who may edit connections but not use a restricted one was given a
    # link to its edit page.
    from tests.api.test_connection_access import _user_with_role

    login(client, user)
    role = client.post("/roles", json={"name": "auditors", "permissions": ["audit:view", "connections:view"]})
    assert role.status_code == 201, role.text
    cfg = {"host": "h", "dbname": "d", "user": "u", "password": "p"}
    body = {"roles": ["source"], "connector": "postgres", "config": cfg}
    assert client.post("/connections", json={**body, "name": "open"}).status_code == 201
    assert client.post("/connections", json={**body, "name": "locked", "access_teams": []}).status_code == 201
    auditor = new_client()
    login(auditor, _user_with_role(api_engine, user.tenant_id, role.json()["id"], "auditor@b.com"))

    def usable(c):
        return {e["target_name"]: e["target_usable"] for e in _events(c, action="connection.")}

    assert usable(client) == {"open": True, "locked": True}
    assert usable(auditor) == {"open": True, "locked": False}
    # Only a connection says so.
    assert {e["target_usable"] for e in _events(client, action="role.")} == {None}


def test_the_page_says_how_many_events_there_are_in_all(client, user):
    login(client, user)
    for i in range(4):
        client.post(
            "/connections",
            json={
                "name": f"c{i}",
                "roles": ["source"],
                "connector": "postgres",
                "config": {"host": "h", "dbname": "d", "user": "u", "password": "p"},
            },
        )

    page = client.get("/audit", params={"limit": 2, "action": "connection."}).json()

    assert len(page["items"]) == 2
    assert page["total"] == 4


def test_out_of_range_paging_is_clamped_like_the_runs_list(client, user):
    login(client, user)
    assert len(client.get("/audit", params={"limit": 0}).json()["items"]) == 1
    assert client.get("/audit", params={"limit": 10_000}).status_code == 200
    assert client.get("/audit", params={"offset": -5}).status_code == 200


def test_one_tenant_never_sees_anothers_events(client, user, api_engine, new_client):
    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.flush()
        new_user(
            s,
            tenant_id=other.id,
            email="elsewhere@x.com",
            password_hash=hash_password("pw"),
            role=UserRole.ADMIN,
        )
        s.commit()
    outsider = new_client()
    outsider.post("/auth/login", json={"email": "elsewhere@x.com", "password": "pw"})
    outsider.post(
        "/connections",
        json={
            "name": "secret-conn",
            "roles": ["source"],
            "connector": "postgres",
            "config": {"host": "h", "dbname": "d", "user": "u", "password": "p"},
        },
    )

    login(client, user)

    assert "secret-conn" not in str(_events(client))


def test_a_failing_audit_write_does_not_fail_the_action(client, user, mocker):
    login(client, user)
    s, d = _connections(client)
    p = client.post("/pipelines", json=_payload(s, d)).json()
    mocker.patch("ferryman.api.audit._insert", side_effect=RuntimeError("audit store down"))

    r = client.post(f"/pipelines/{p['id']}/pause")

    assert r.status_code == 200
    assert r.json()["status"] == "PAUSED"


def test_a_time_with_no_zone_is_utc_whatever_the_database_session_is_set_to(client, user, mocker):
    # As the runs list reads one: handed over bare, PostgreSQL reads it in its session's zone.
    from datetime import datetime, timezone

    login(client, user)
    given = mocker.patch("ferryman.api.audit.in_utc", side_effect=lambda t: t.replace(tzinfo=timezone.utc))
    client.get("/audit", params={"since": "2026-10-19T08:00:00", "until": "2026-10-20T08:00:00"})
    assert [c.args[0] for c in given.call_args_list] == [datetime(2026, 10, 19, 8), datetime(2026, 10, 20, 8)]
