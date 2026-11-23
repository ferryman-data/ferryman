import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from tests.api.conftest import login

from ferryman.connectors.base import AccessCheck
from ferryman.db.models.audit import AuditEvent
from ferryman.db.models.connection import Connection
from ferryman.db.models.secret import Secret

# The check a connection gets before it is created or edited (#288): it connects as each of its
# roles and asks what its credentials may do, saves nothing, and is what the list's Test runs too.

_PG = {
    "roles": ["source"],
    "connector": "postgres",
    "config": {"host": "h", "dbname": "d", "user": "u", "password": "s3cret", "schema": "src"},
}
_SRC = "ferryman.connectors.sources.postgres.PostgresSource"
_DST = "ferryman.connectors.destinations.postgres.PostgresDestination"


@pytest.fixture
def connected(mocker):
    # Both Postgres connectors connect to nothing and answer the checks given; what each was
    # handed to connect with is kept.
    seen = {"source": [], "destination": []}
    answers = {"source": [AccessCheck("May use schema src", "passed")], "destination": []}
    for role, path in (("source", _SRC), ("destination", _DST)):
        mocker.patch(f"{path}.connect", side_effect=lambda config, role=role: seen[role].append(config))
        mocker.patch(f"{path}.access_checks", side_effect=lambda role=role: list(answers[role]))
        mocker.patch(f"{path}.close")
    return seen, answers


def _counts(api_engine):
    with Session(api_engine) as s:
        return (
            s.scalar(select(func.count()).select_from(Connection)),
            s.scalar(select(func.count()).select_from(Secret)),
            s.scalar(select(func.count()).select_from(AuditEvent)),
        )


def test_the_check_needs_a_sign_in(client):
    assert client.post("/connections/check", json=_PG).status_code == 401


def test_a_connection_that_connects_and_may_do_its_work_passes(client, user, connected):
    login(client, user)

    r = client.post("/connections/check", json=_PG)

    assert r.status_code == 200, r.text
    assert r.json() == {
        "ok": True,
        "checks": [
            {"role": "source", "check": "Connects", "outcome": "passed", "detail": None, "fix": None},
            {"role": "source", "check": "May use schema src", "outcome": "passed", "detail": None, "fix": None},
        ],
    }


def test_the_secret_is_connected_with_as_typed_and_nothing_is_stored(client, user, api_engine, connected):
    seen, _ = connected
    login(client, user)
    before = _counts(api_engine)

    assert client.post("/connections/check", json=_PG).status_code == 200

    assert seen["source"][0]["password"] == "s3cret"
    assert _counts(api_engine) == before, "a connection, a secret or an audit event was stored"


def test_a_failed_right_fails_the_check_with_its_reason_and_fix(client, user, connected):
    _, answers = connected
    answers["source"] = [
        AccessCheck(
            "May use schema src", "failed", "u has no USAGE on schema src.", 'GRANT USAGE ON SCHEMA "src" TO "u";'
        )
    ]
    login(client, user)

    body = client.post("/connections/check", json=_PG).json()

    assert body["ok"] is False
    assert body["checks"][1] == {
        "role": "source",
        "check": "May use schema src",
        "outcome": "failed",
        "detail": "u has no USAGE on schema src.",
        "fix": 'GRANT USAGE ON SCHEMA "src" TO "u";',
    }


def test_what_could_not_be_checked_does_not_fail_it(client, user, connected):
    _, answers = connected
    answers["source"] = [AccessCheck("May use its schema", "not_checked", "No schema is set.")]
    login(client, user)

    body = client.post("/connections/check", json=_PG).json()

    assert body["ok"] is True
    assert body["checks"][1]["outcome"] == "not_checked"


def test_a_connection_that_does_not_connect_fails_and_asks_nothing_more(client, user, mocker):
    mocker.patch(f"{_SRC}.connect", side_effect=OSError("connection refused"))
    asked = mocker.patch(f"{_SRC}.access_checks")
    mocker.patch(f"{_SRC}.close")
    login(client, user)

    body = client.post("/connections/check", json=_PG).json()

    assert body == {
        "ok": False,
        "checks": [
            {"role": "source", "check": "Connects", "outcome": "failed", "detail": "connection refused", "fix": None}
        ],
    }
    asked.assert_not_called()


def test_each_role_of_a_connection_that_is_both_is_checked(client, user, connected):
    _, answers = connected
    answers["destination"] = [AccessCheck("May create tables in schema src", "failed", "no CREATE")]
    login(client, user)

    body = client.post("/connections/check", json={**_PG, "roles": ["source", "destination"]}).json()

    assert [(c["role"], c["check"], c["outcome"]) for c in body["checks"]] == [
        ("source", "Connects", "passed"),
        ("source", "May use schema src", "passed"),
        ("destination", "Connects", "passed"),
        ("destination", "May create tables in schema src", "failed"),
    ]
    assert body["ok"] is False


def test_a_check_that_itself_fails_is_reported_not_raised(client, user, mocker):
    mocker.patch(f"{_SRC}.connect")
    mocker.patch(f"{_SRC}.access_checks", side_effect=RuntimeError("catalog unavailable"))
    closed = mocker.patch(f"{_SRC}.close")
    login(client, user)

    r = client.post("/connections/check", json=_PG)

    assert r.status_code == 200
    assert r.json()["ok"] is False
    assert r.json()["checks"][1] == {
        "role": "source",
        "check": "What it may do",
        "outcome": "failed",
        "detail": "Could not ask: catalog unavailable",
        "fix": None,
    }
    closed.assert_called()


def test_a_panic_inside_a_connector_is_a_failed_check_not_a_500(client, user, mocker):
    # delta-rs panics arrive as a BaseException, which `except Exception` lets by.
    class Panic(BaseException):
        pass

    mocker.patch(f"{_SRC}.connect", side_effect=Panic("rust panicked"))
    mocker.patch(f"{_SRC}.close")
    login(client, user)

    r = client.post("/connections/check", json=_PG)

    assert r.status_code == 200
    assert (r.json()["ok"], r.json()["checks"][0]["detail"]) == (False, "rust panicked")


def test_settings_a_save_would_refuse_are_refused_the_same_way(client, user, connected):
    login(client, user)

    missing = client.post("/connections/check", json={**_PG, "config": {"host": "h"}})
    assert missing.status_code == 400

    ref = client.post("/connections/check", json={**_PG, "config": {**_PG["config"], "password": "kv:" + "a" * 32}})
    assert ref.status_code == 400
    assert "cannot be set directly" in ref.json()["detail"]

    unknown = client.post("/connections/check", json={**_PG, "connector": "nope"})
    assert unknown.status_code == 400


def test_a_new_connections_check_names_its_connector_and_roles(client, user):
    login(client, user)
    assert client.post("/connections/check", json={"config": _PG["config"]}).status_code == 422


# --- an edit ---


def _saved(client, **over):
    body = {"name": "prod-pg", **_PG, **over}
    r = client.post("/connections", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_an_edits_check_connects_with_the_stored_secret_while_nothing_else_changed(client, user, connected):
    seen, _ = connected
    login(client, user)
    saved = _saved(client)

    r = client.post("/connections/check", json={"connection_id": saved["id"], "config": saved["config"]})

    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert seen["source"][0]["password"] == "s3cret"


def test_an_edits_check_never_sends_the_stored_secret_to_a_changed_host(client, user, connected):
    # As the save: whoever may edit a connection could otherwise point it at a host of theirs and
    # have the stored password sent there.
    seen, _ = connected
    login(client, user)
    saved = _saved(client)
    moved = {**saved["config"], "host": "attacker.example"}

    r = client.post("/connections/check", json={"connection_id": saved["id"], "config": moved})

    assert r.status_code == 400
    assert "re-enter the value" in r.json()["detail"]
    assert seen["source"] == []


def test_an_edits_check_uses_a_retyped_secret_with_changed_settings(client, user, connected):
    seen, _ = connected
    login(client, user)
    saved = _saved(client)
    moved = {**saved["config"], "host": "new-host", "password": "n3w"}

    r = client.post("/connections/check", json={"connection_id": saved["id"], "config": moved})

    assert r.status_code == 200, r.text
    assert (seen["source"][0]["host"], seen["source"][0]["password"]) == ("new-host", "n3w")


def test_an_edits_check_changes_nothing_of_the_connection(client, user, api_engine, connected):
    login(client, user)
    saved = _saved(client)
    before = _counts(api_engine)
    moved = {**saved["config"], "host": "new-host", "password": "n3w"}

    assert client.post("/connections/check", json={"connection_id": saved["id"], "config": moved}).status_code == 200

    assert _counts(api_engine) == before
    assert client.get(f"/connections/{saved['id']}").json()["config"] == saved["config"]


def test_an_edits_check_can_add_a_role(client, user, connected):
    seen, _ = connected
    login(client, user)
    saved = _saved(client)

    body = client.post(
        "/connections/check",
        json={"connection_id": saved["id"], "config": saved["config"], "roles": ["source", "destination"]},
    ).json()

    assert {c["role"] for c in body["checks"]} == {"source", "destination"}


def test_an_edits_check_of_an_unknown_connection_is_not_found(client, user):
    login(client, user)
    r = client.post("/connections/check", json={"connection_id": str(uuid.uuid4()), "config": _PG["config"]})
    assert r.status_code == 404


# --- who may ---


def _key(client, *permissions):
    made = client.post("/api-keys", json={"name": f"k-{uuid.uuid4().hex[:6]}", "permissions": list(permissions)})
    assert made.status_code == 201, made.text
    return {"Authorization": f"Bearer {made.json()['token']}"}


def test_a_new_connections_check_needs_the_right_to_create_one(client, new_client, user, connected):
    login(client, user)
    saved = _saved(client)
    bare = new_client(csrf=False)

    viewer = _key(client, "connections:view", "connections:test", "connections:update")
    assert bare.post("/connections/check", json=_PG, headers=viewer).status_code == 403

    creator = _key(client, "connections:view", "connections:create")
    assert bare.post("/connections/check", json=_PG, headers=creator).status_code == 200
    # Not an edit's: creating gives no right to another connection's stored secret.
    edit = {"connection_id": saved["id"], "config": saved["config"]}
    assert bare.post("/connections/check", json=edit, headers=creator).status_code == 403


def test_an_edits_check_needs_the_right_to_edit_and_the_connections_own_access(
    client, new_client, user, member, connected
):
    login(client, user)
    restricted = _saved(client, access_roles=[])
    as_member = new_client()
    login(as_member, member)

    r = as_member.post("/connections/check", json={"connection_id": restricted["id"], "config": restricted["config"]})

    assert r.status_code in (403, 404)


def test_the_check_is_limited_for_each_caller(client, user, connected):
    login(client, user)
    statuses = [client.post("/connections/check", json=_PG).status_code for _ in range(25)]

    assert statuses[:20] == [200] * 20
    assert statuses[20] == 429


# --- the saved connection's Test ---


def test_test_answers_the_same_checks_and_keeps_its_old_fields(client, user, connected):
    _, answers = connected
    answers["source"] = [AccessCheck("May use schema src", "failed", "u has no USAGE on schema src.")]
    login(client, user)
    saved = _saved(client)

    body = client.post(f"/connections/{saved['id']}/test").json()

    assert body["ok"] is False
    assert body["error"] == "May use schema src: u has no USAGE on schema src."
    assert [(c["check"], c["outcome"]) for c in body["checks"]] == [
        ("Connects", "passed"),
        ("May use schema src", "failed"),
    ]


def test_test_passes_with_every_check_listed(client, user, connected):
    login(client, user)
    saved = _saved(client)

    body = client.post(f"/connections/{saved['id']}/test").json()

    assert (body["ok"], body["error"]) == (True, None)
    assert [c["outcome"] for c in body["checks"]] == ["passed", "passed"]


def test_nothing_of_ours_is_open_while_it_connects(client, user, api_engine, mocker):
    # The secrets are worked out in a transaction, which is rolled back before any connector
    # connects: a connect can take ten seconds, and must hold no lock and leave nothing behind.
    from sqlalchemy import event

    order = []
    mocker.patch(f"{_SRC}.connect", side_effect=lambda config: order.append("connect"))
    mocker.patch(f"{_SRC}.access_checks", return_value=[])
    mocker.patch(f"{_SRC}.close")
    login(client, user)
    saved = _saved(client)

    def rolled_back(conn):
        order.append("rollback")

    def began(conn):
        order.append("begin")

    event.listen(api_engine, "rollback", rolled_back)
    event.listen(api_engine, "begin", began)
    try:
        moved = {**saved["config"], "host": "new-host", "password": "n3w"}
        r = client.post("/connections/check", json={"connection_id": saved["id"], "config": moved})
    finally:
        event.remove(api_engine, "rollback", rolled_back)
        event.remove(api_engine, "begin", began)

    assert r.status_code == 200, r.text
    at = order.index("connect")
    assert "rollback" in order[:at], order
    # Rolled back last before it connected, with nothing begun since.
    assert order[:at][-1] == "rollback", order
