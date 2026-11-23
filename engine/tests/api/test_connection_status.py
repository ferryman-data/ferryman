import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from tests.api.conftest import login

from ferryman.db.models.audit import AuditEvent
from ferryman.db.models.pipeline import Pipeline

# A connection's own state (#484): paused or disabled by whoever may edit it, and back.

_PG = {
    "name": "prod-pg",
    "roles": ["source"],
    "connector": "postgres",
    "config": {"host": "h", "dbname": "d", "user": "u", "password": "s3cret"},
}
_WH = {**_PG, "name": "wh", "roles": ["destination"], "config": {**_PG["config"], "dbname": "dw"}}


def _pipeline(client, src, dst, name, **extra):
    body = {
        "name": name,
        "source_connection_id": src,
        "destination_connection_id": dst,
        "stream": "orders",
        "read_strategy": "FULL_LOAD",
        "write_mode": "MERGE",
        "delete_strategy": "IGNORE",
        "primary_key_columns": ["id"],
        "schedule_type": "MANUAL",
        **extra,
    }
    r = client.post("/pipelines", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _connections(client):
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    return src, wh


def test_a_new_connection_is_active(client, user):
    login(client, user)
    created = client.post("/connections", json=_PG)
    assert created.json()["status"] == "ACTIVE"
    assert client.get(f"/connections/{created.json()['id']}").json()["status"] == "ACTIVE"
    assert client.get("/connections").json()[0]["status"] == "ACTIVE"


@pytest.mark.parametrize("action", ["pause", "resume", "disable", "enable"])
def test_the_actions_need_a_sign_in(action, client):
    assert client.post(f"/connections/{uuid.uuid4()}/{action}").status_code == 401


@pytest.mark.parametrize(
    "steps, status",
    [
        (["pause"], "PAUSED"),
        (["pause", "pause"], "PAUSED"),
        (["pause", "resume"], "ACTIVE"),
        (["resume"], "ACTIVE"),
        (["disable"], "DISABLED"),
        (["pause", "disable"], "DISABLED"),
        (["disable", "disable"], "DISABLED"),
        (["disable", "enable"], "ACTIVE"),
        (["enable"], "ACTIVE"),
    ],
)
def test_each_action_leaves_the_connection_in_its_state(steps, status, client, user):
    login(client, user)
    conn = client.post("/connections", json=_PG).json()
    for step in steps:
        r = client.post(f"/connections/{conn['id']}/{step}")
        assert r.status_code == 200, r.text
    assert r.json()["status"] == status
    assert client.get(f"/connections/{conn['id']}").json()["status"] == status


@pytest.mark.parametrize("steps", [["disable", "pause"], ["disable", "resume"], ["pause", "enable"]])
def test_an_action_that_does_not_fit_the_state_is_refused(steps, client, user):
    # A disabled connection is enabled, never resumed or paused; a paused one is resumed.
    login(client, user)
    conn = client.post("/connections", json=_PG).json()
    assert client.post(f"/connections/{conn['id']}/{steps[0]}").status_code == 200

    r = client.post(f"/connections/{conn['id']}/{steps[1]}")

    assert r.status_code == 409
    assert steps[1] in r.json()["detail"]


def test_an_unknown_connection_is_not_found(client, user):
    login(client, user)
    assert client.post(f"/connections/{uuid.uuid4()}/pause").status_code == 404


def test_an_edit_cannot_set_the_status(client, user):
    login(client, user)
    conn = client.post("/connections", json=_PG).json()
    body = {"name": conn["name"], "config": conn["config"], "status": "DISABLED"}

    assert client.patch(f"/connections/{conn['id']}", json=body).status_code == 200

    assert client.get(f"/connections/{conn['id']}").json()["status"] == "ACTIVE"


def test_pausing_a_connection_changes_no_pipelines_own_status(client, user):
    login(client, user)
    src, wh = _connections(client)
    active = _pipeline(client, src["id"], wh["id"], "active")
    paused = _pipeline(client, src["id"], wh["id"], "paused", target_config={"table": "t2"})
    assert client.post(f"/pipelines/{paused['id']}/pause").status_code == 200

    assert client.post(f"/connections/{src['id']}/pause").status_code == 200
    assert client.get(f"/pipelines/{active['id']}").json()["status"] == "ACTIVE"
    assert client.get(f"/pipelines/{paused['id']}").json()["status"] == "PAUSED"

    assert client.post(f"/connections/{src['id']}/resume").status_code == 200
    assert client.get(f"/pipelines/{active['id']}").json()["status"] == "ACTIVE"
    assert client.get(f"/pipelines/{paused['id']}").json()["status"] == "PAUSED"


def _sla_since(api_engine, pipeline_id):
    with Session(api_engine) as s:
        since = s.get(Pipeline, uuid.UUID(pipeline_id)).sla_since
    return since if since is None or since.tzinfo else since.replace(tzinfo=timezone.utc)


@pytest.mark.parametrize("hold, back", [("pause", "resume"), ("disable", "enable")])
def test_coming_back_starts_the_sla_of_its_active_pipelines_from_then(hold, back, client, user, api_engine):
    # Time held is not lateness, as time a pipeline is itself paused is not.
    login(client, user)
    src, wh = _connections(client)
    held = _pipeline(client, src["id"], wh["id"], "held")
    own_pause = _pipeline(client, src["id"], wh["id"], "own", target_config={"table": "t2"})
    assert client.post(f"/pipelines/{own_pause['id']}/pause").status_code == 200
    was = _sla_since(api_engine, own_pause["id"])
    assert client.post(f"/connections/{src['id']}/{hold}").status_code == 200
    before = datetime.now(timezone.utc)

    assert client.post(f"/connections/{src['id']}/{back}").status_code == 200

    assert before <= _sla_since(api_engine, held["id"]) <= datetime.now(timezone.utc)
    # Not a pipeline that is paused itself: its SLA starts when it is resumed.
    assert _sla_since(api_engine, own_pause["id"]) == was


def test_a_pipeline_still_held_by_its_other_connection_keeps_its_sla_start(client, user, api_engine):
    login(client, user)
    src, wh = _connections(client)
    p = _pipeline(client, src["id"], wh["id"], "both-held")
    assert client.post(f"/connections/{src['id']}/pause").status_code == 200
    assert client.post(f"/connections/{wh['id']}/pause").status_code == 200

    assert client.post(f"/connections/{src['id']}/resume").status_code == 200
    assert _sla_since(api_engine, p["id"]) is None

    before = datetime.now(timezone.utc)
    assert client.post(f"/connections/{wh['id']}/resume").status_code == 200
    assert _sla_since(api_engine, p["id"]) >= before


def test_resuming_a_connection_that_was_not_held_moves_no_sla(client, user, api_engine):
    login(client, user)
    src, wh = _connections(client)
    p = _pipeline(client, src["id"], wh["id"], "untouched")

    assert client.post(f"/connections/{src['id']}/resume").status_code == 200

    assert _sla_since(api_engine, p["id"]) is None


def test_every_change_of_state_is_recorded(client, user, api_engine):
    login(client, user)
    conn = client.post("/connections", json=_PG).json()
    for action in ("pause", "resume", "disable", "enable"):
        assert client.post(f"/connections/{conn['id']}/{action}").status_code == 200

    with Session(api_engine) as s:
        events = s.scalars(
            select(AuditEvent).where(AuditEvent.action.like("connection.%")).order_by(AuditEvent.created_at)
        ).all()
    recorded = [(e.action, e.target_type, str(e.target_id), e.target_name) for e in events]
    assert recorded == [
        ("connection.create", "connection", conn["id"], "prod-pg"),
        ("connection.pause", "connection", conn["id"], "prod-pg"),
        ("connection.resume", "connection", conn["id"], "prod-pg"),
        ("connection.disable", "connection", conn["id"], "prod-pg"),
        ("connection.enable", "connection", conn["id"], "prod-pg"),
    ]


def test_using_a_connection_or_operating_pipelines_does_not_allow_pausing_it(client, new_client, user):
    login(client, user)
    conn = client.post("/connections", json=_PG).json()
    made = client.post(
        "/api-keys",
        json={
            "name": "ops",
            "permissions": ["connections:view", "connections:use", "runs:view", "pipelines:view", "pipelines:operate"],
        },
    )
    assert made.status_code == 201, made.text
    token = made.json()["token"]
    key = {"Authorization": f"Bearer {token}"}
    bare = new_client(csrf=False)

    for action in ("pause", "resume", "disable", "enable"):
        assert bare.post(f"/connections/{conn['id']}/{action}", headers=key).status_code == 403
    assert client.get(f"/connections/{conn['id']}").json()["status"] == "ACTIVE"


def test_a_restricted_connection_is_paused_only_by_someone_who_may_use_it(client, new_client, user, member):
    # As any other edit of it: the permission, and the connection's own access.
    login(client, user)
    conn = client.post("/connections", json={**_PG, "access_roles": []}).json()
    as_member = new_client()
    login(as_member, member)

    r = as_member.post(f"/connections/{conn['id']}/pause")

    assert r.status_code in (403, 404)
    assert client.get(f"/connections/{conn['id']}").json()["status"] == "ACTIVE"


# --- what a held connection refuses, and what gives way to it ---


def _queued_run(api_engine, tenant_id, pipeline_id, *, scheduled_ago=60):
    # Due: a scheduled run whose time has come (or a manual one, scheduled_ago=None).
    from ferryman.db.models.pipeline_run import PipelineRun
    from ferryman.enums import RunStatus

    now = datetime.now(timezone.utc)
    with Session(api_engine) as s:
        run = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            pipeline_id=uuid.UUID(pipeline_id),
            status=RunStatus.QUEUED,
            queued_at=now,
            scheduled_for=None if scheduled_ago is None else now - timedelta(seconds=scheduled_ago),
        )
        s.add(run)
        s.commit()
        return str(run.id)


def _run_status(client, run_id):
    return client.get(f"/runs/{run_id}").json()["status"]


@pytest.mark.parametrize("end", ["source", "destination"])
@pytest.mark.parametrize("hold", ["pause", "disable"])
def test_run_now_is_refused_while_either_connection_is_held(end, hold, client, user):
    login(client, user)
    src, wh = _connections(client)
    p = _pipeline(client, src["id"], wh["id"], "manual")
    held = src if end == "source" else wh
    assert client.post(f"/connections/{held['id']}/{hold}").status_code == 200

    r = client.post(f"/pipelines/{p['id']}/runs")

    assert r.status_code == 409
    state = "paused" if hold == "pause" else "disabled"
    assert r.json()["detail"].startswith(f"{held['name']} is {state}: nothing runs through it until it is ")
    assert client.get(f"/pipelines/{p['id']}/runs").json()["total"] == 0


def test_run_now_works_again_once_the_connection_is_back(client, user):
    login(client, user)
    src, wh = _connections(client)
    p = _pipeline(client, src["id"], wh["id"], "manual")
    assert client.post(f"/connections/{src['id']}/pause").status_code == 200
    assert client.post(f"/connections/{src['id']}/resume").status_code == 200

    assert client.post(f"/pipelines/{p['id']}/runs").status_code == 201


@pytest.mark.parametrize("end", ["source", "destination"])
def test_no_pipeline_is_created_on_a_disabled_connection(end, client, user):
    login(client, user)
    src, wh = _connections(client)
    held = src if end == "source" else wh
    assert client.post(f"/connections/{held['id']}/disable").status_code == 200
    body = {
        "name": "new",
        "source_connection_id": src["id"],
        "destination_connection_id": wh["id"],
        "stream": "orders",
        "read_strategy": "FULL_LOAD",
        "write_mode": "MERGE",
        "delete_strategy": "IGNORE",
        "primary_key_columns": ["id"],
        "schedule_type": "MANUAL",
    }

    r = client.post("/pipelines", json=body)

    assert r.status_code == 409
    assert r.json()["detail"] == f"{held['name']} is disabled: no pipeline can be created on it until it is enabled."
    assert client.get("/pipelines").json() == []


def test_a_pipeline_is_created_on_a_paused_connection(client, user):
    login(client, user)
    src, wh = _connections(client)
    assert client.post(f"/connections/{src['id']}/pause").status_code == 200

    assert _pipeline(client, src["id"], wh["id"], "waits")["status"] == "ACTIVE"


def test_validating_a_pipeline_on_a_disabled_connection_says_so(client, user, mocker):
    login(client, user)
    src, wh = _connections(client)
    assert client.post(f"/connections/{wh['id']}/disable").status_code == 200
    body = {
        "source_connection_id": src["id"],
        "destination_connection_id": wh["id"],
        "stream": "orders",
        "read_strategy": "FULL_LOAD",
        "write_mode": "MERGE",
        "delete_strategy": "IGNORE",
        "primary_key_columns": ["id"],
    }

    r = client.post("/pipelines/validate", json=body)

    assert r.status_code == 200, r.text
    assert r.json()["valid"] is False
    assert r.json()["errors"] == ["wh is disabled: no pipeline can be created on it until it is enabled."]


def test_a_held_queued_run_does_not_stop_its_connection_being_moved(client, user, api_engine):
    # The maintenance case itself: pause, point the connection at the new server, resume. A queued
    # run that is due counts as a run in progress to the move, which would refuse.
    login(client, user)
    src, wh = _connections(client)
    p = _pipeline(client, src["id"], wh["id"], "moved")
    scheduled = _queued_run(api_engine, user.tenant_id, p["id"])
    assert client.post(f"/connections/{wh['id']}/pause").status_code == 200
    config = {**wh["config"], "password": "s3cret", "host": "new-host"}

    r = client.patch(f"/connections/{wh['id']}", json={"name": wh["name"], "config": config})

    assert r.status_code == 200, r.text
    assert _run_status(client, scheduled) == "CANCELED"


def test_a_due_queued_run_still_stops_a_move_when_nothing_holds_it(client, user, api_engine):
    login(client, user)
    src, wh = _connections(client)
    p = _pipeline(client, src["id"], wh["id"], "moved")
    scheduled = _queued_run(api_engine, user.tenant_id, p["id"])
    config = {**wh["config"], "password": "s3cret", "host": "new-host"}

    r = client.patch(f"/connections/{wh['id']}", json={"name": wh["name"], "config": config})

    assert r.status_code == 409
    assert _run_status(client, scheduled) == "QUEUED"


@pytest.mark.parametrize("scheduled_ago", [60, None])
def test_a_held_queued_run_does_not_stop_its_pipeline_being_deleted(scheduled_ago, client, user, api_engine, mocker):
    dest = mocker.Mock()
    mocker.patch("ferryman.api.pipelines._connected_destination", return_value=dest)
    login(client, user)
    src, wh = _connections(client)
    p = _pipeline(client, src["id"], wh["id"], "gone")
    _queued_run(api_engine, user.tenant_id, p["id"], scheduled_ago=scheduled_ago)
    assert client.post(f"/connections/{src['id']}/pause").status_code == 200

    r = client.delete(f"/pipelines/{p['id']}")

    assert r.status_code in (200, 204), r.text
    assert client.get(f"/pipelines/{p['id']}").status_code == 404


def test_a_held_queued_run_does_not_stop_its_pipelines_behavior_being_edited(client, user, api_engine):
    login(client, user)
    src, wh = _connections(client)
    p = _pipeline(client, src["id"], wh["id"], "edited")
    scheduled = _queued_run(api_engine, user.tenant_id, p["id"])
    assert client.post(f"/connections/{src['id']}/pause").status_code == 200

    r = client.patch(f"/pipelines/{p['id']}", json={"write_mode": "APPEND"})

    assert r.status_code == 200, r.text
    assert _run_status(client, scheduled) == "CANCELED"


def test_pausing_a_pipeline_still_leaves_a_manual_run_its_connection_holds(client, user, api_engine):
    # A pipeline's own pause cancels what the scheduler queued, never a run someone asked for.
    login(client, user)
    src, wh = _connections(client)
    p = _pipeline(client, src["id"], wh["id"], "kept")
    manual = _queued_run(api_engine, user.tenant_id, p["id"], scheduled_ago=None)
    assert client.post(f"/connections/{src['id']}/pause").status_code == 200

    assert client.post(f"/pipelines/{p['id']}/pause").status_code == 200

    assert _run_status(client, manual) == "QUEUED"


# --- what a held pipeline and its queued run answer ---


@pytest.mark.parametrize("hold, state", [("pause", "PAUSED"), ("disable", "DISABLED")])
def test_a_held_pipeline_says_which_connection_holds_it(hold, state, client, user):
    login(client, user)
    src, wh = _connections(client)
    p = _pipeline(client, src["id"], wh["id"], "held")
    assert p["held_by"] is None
    assert client.post(f"/connections/{wh['id']}/{hold}").status_code == 200

    want = {"connection_id": wh["id"], "connection_name": "wh", "state": state}
    one = client.get(f"/pipelines/{p['id']}").json()
    assert one["held_by"] == want
    assert one["status"] == "ACTIVE", "the pipeline's own status is not the connection's"
    assert client.get("/pipelines").json()[0]["held_by"] == want
    flow = client.get("/flow").json()
    assert [f["held_by"] for f in flow["pipelines"] if f["id"] == p["id"]] == [want]


def test_a_held_pipeline_has_no_next_run(client, user):
    login(client, user)
    src, wh = _connections(client)
    p = _pipeline(
        client,
        src["id"],
        wh["id"],
        "scheduled",
        schedule_type="FIXED_INTERVAL",
        schedule_config={"interval_seconds": 3600},
    )
    assert client.get(f"/pipelines/{p['id']}").json()["next_run"] is not None
    assert client.post(f"/connections/{src['id']}/pause").status_code == 200

    assert client.get(f"/pipelines/{p['id']}").json()["next_run"] is None
    assert client.get("/pipelines").json()[0]["next_run"] is None

    assert client.post(f"/connections/{src['id']}/resume").status_code == 200
    assert client.get(f"/pipelines/{p['id']}").json()["next_run"] is not None


@pytest.mark.parametrize("hold, reason", [("pause", "paused"), ("disable", "disabled")])
def test_a_queued_run_says_it_waits_on_a_held_connection(hold, reason, client, user, api_engine):
    login(client, user)
    src, wh = _connections(client)
    p = _pipeline(client, src["id"], wh["id"], "waiting")
    run_id = _queued_run(api_engine, user.tenant_id, p["id"])
    assert client.get(f"/runs/{run_id}").json()["waiting_on"] is None
    assert client.post(f"/connections/{src['id']}/{hold}").status_code == 200

    want = {"connection_id": src["id"], "connection_name": "prod-pg", "limit": None, "reason": reason}
    assert client.get(f"/runs/{run_id}").json()["waiting_on"] == want
    listed = {r["id"]: r for r in client.get("/runs").json()["items"]}
    assert listed[run_id]["waiting_on"] == want


def test_a_run_waiting_on_a_limit_says_so_as_its_reason(client, user, api_engine):
    from ferryman.db.models.pipeline_run import PipelineRun
    from ferryman.enums import RunStatus

    login(client, user)
    src = client.post("/connections", json={**_PG, "max_concurrent_runs": 1}).json()
    wh = client.post("/connections", json=_WH).json()
    first = _pipeline(client, src["id"], wh["id"], "first")
    second = _pipeline(client, src["id"], wh["id"], "second", target_config={"table": "t2"})
    running = _queued_run(api_engine, user.tenant_id, first["id"])
    with Session(api_engine) as s:
        s.get(PipelineRun, uuid.UUID(running)).status = RunStatus.RUNNING
        s.commit()
    waiting = _queued_run(api_engine, user.tenant_id, second["id"])

    assert client.get(f"/runs/{waiting}").json()["waiting_on"] == {
        "connection_id": src["id"],
        "connection_name": "prod-pg",
        "limit": 1,
        "reason": "limit",
    }


def test_a_held_connection_is_named_before_a_full_one(client, user, api_engine):
    from ferryman.db.models.pipeline_run import PipelineRun
    from ferryman.enums import RunStatus

    login(client, user)
    src = client.post("/connections", json={**_PG, "max_concurrent_runs": 1}).json()
    wh = client.post("/connections", json=_WH).json()
    first = _pipeline(client, src["id"], wh["id"], "first")
    second = _pipeline(client, src["id"], wh["id"], "second", target_config={"table": "t2"})
    running = _queued_run(api_engine, user.tenant_id, first["id"])
    with Session(api_engine) as s:
        s.get(PipelineRun, uuid.UUID(running)).status = RunStatus.RUNNING
        s.commit()
    waiting = _queued_run(api_engine, user.tenant_id, second["id"])
    assert client.post(f"/connections/{wh['id']}/pause").status_code == 200

    on = client.get(f"/runs/{waiting}").json()["waiting_on"]

    assert (on["connection_id"], on["reason"], on["limit"]) == (wh["id"], "paused", None)


def test_a_retry_in_its_backoff_on_a_held_connection_says_it_waits_too(client, user, api_engine):
    # Unlike a limit: the connection holds it whether or not its time has come.
    login(client, user)
    src, wh = _connections(client)
    p = _pipeline(client, src["id"], wh["id"], "backing-off")
    run_id = _queued_run(api_engine, user.tenant_id, p["id"], scheduled_ago=-3600)
    assert client.post(f"/connections/{src['id']}/pause").status_code == 200

    assert client.get(f"/runs/{run_id}").json()["waiting_on"]["reason"] == "paused"


def test_a_run_in_progress_on_a_held_connection_waits_on_nothing(client, user, api_engine):
    from ferryman.db.models.pipeline_run import PipelineRun
    from ferryman.enums import RunStatus

    login(client, user)
    src, wh = _connections(client)
    p = _pipeline(client, src["id"], wh["id"], "running")
    run_id = _queued_run(api_engine, user.tenant_id, p["id"])
    with Session(api_engine) as s:
        s.get(PipelineRun, uuid.UUID(run_id)).status = RunStatus.RUNNING
        s.commit()
    assert client.post(f"/connections/{src['id']}/pause").status_code == 200

    assert client.get(f"/runs/{run_id}").json()["waiting_on"] is None


def test_without_pipelines_view_a_held_run_names_no_connection(client, new_client, user, api_engine):
    login(client, user)
    src, wh = _connections(client)
    p = _pipeline(client, src["id"], wh["id"], "private")
    run_id = _queued_run(api_engine, user.tenant_id, p["id"])
    assert client.post(f"/connections/{src['id']}/pause").status_code == 200
    made = client.post("/api-keys", json={"name": "runs only", "permissions": ["runs:view"]})
    assert made.status_code == 201, made.text
    bare = new_client(csrf=False)

    on = bare.get(f"/runs/{run_id}", headers={"Authorization": f"Bearer {made.json()['token']}"}).json()["waiting_on"]

    assert on == {"connection_id": None, "connection_name": None, "limit": None, "reason": "paused"}


def test_a_failed_run_on_a_held_connection_says_its_retry_waits_for_the_connection(client, user, api_engine):
    # The scheduler queues no retry while the connection is held: "will be retried shortly" was
    # untrue for the whole of a maintenance window (the branch's review).
    from ferryman.db.models.pipeline_run import PipelineRun
    from ferryman.enums import RunStatus

    login(client, user)
    src, wh = _connections(client)
    p = _pipeline(client, src["id"], wh["id"], "failing")
    run_id = _queued_run(api_engine, user.tenant_id, p["id"])
    with Session(api_engine) as s:
        run = s.get(PipelineRun, uuid.UUID(run_id))
        run.status, run.attempt, run.error_message = RunStatus.FAILED, 1, "boom"
        s.commit()
    assert client.get(f"/runs/{run_id}").json()["retry"] == "pending"

    assert client.post(f"/connections/{wh['id']}/pause").status_code == 200
    assert client.get(f"/runs/{run_id}").json()["retry"] == "held"
    listed = {r["id"]: r for r in client.get("/runs").json()["items"]}
    assert listed[run_id]["retry"] == "held"

    assert client.post(f"/connections/{wh['id']}/resume").status_code == 200
    assert client.get(f"/runs/{run_id}").json()["retry"] == "pending"


def test_a_delete_is_not_undone_by_its_connection_coming_back_while_it_drops_the_table(
    client, user, api_engine, mocker
):
    # The held manual run passed the delete's early check as held. Were the connection resumed
    # during the destination work, the last check found a run in progress and restored a pipeline
    # whose table was already dropped (Copilot's review of #485). It is canceled first.
    login(client, user)
    src, wh = _connections(client)
    p = _pipeline(client, src["id"], wh["id"], "gone")
    manual = _queued_run(api_engine, user.tenant_id, p["id"], scheduled_ago=None)
    assert client.post(f"/connections/{src['id']}/pause").status_code == 200
    resumer = client

    def back_during_the_drop(*args, **kwargs):
        assert resumer.post(f"/connections/{src['id']}/resume").status_code == 200
        return mocker.Mock()

    mocker.patch("ferryman.api.pipelines._connected_destination", side_effect=back_during_the_drop)

    r = client.delete(f"/pipelines/{p['id']}?drop_destination_table=true")

    assert r.status_code in (200, 204), r.text
    assert client.get(f"/pipelines/{p['id']}").status_code == 404
    assert client.get(f"/runs/{manual}").status_code == 404


def test_run_now_is_refused_by_a_pause_that_lands_after_it_read_the_connection(client, user, api_engine, mocker):
    # The pipeline's lock does not hold back its connection's pause: one committed after the
    # held check and before the insert got a run queued in the hold (Copilot's second review of
    # #485). The insert asks again itself.
    from ferryman.api import runs as runs_service
    from ferryman.db.models.pipeline_run import PipelineRun

    login(client, user)
    src, wh = _connections(client)
    p = _pipeline(client, src["id"], wh["id"], "raced")
    assert client.post(f"/connections/{wh['id']}/pause").status_code == 200
    real, calls = runs_service.holders, []

    def stale_once(session, ids):
        calls.append(1)
        return {} if len(calls) == 1 else real(session, ids)

    mocker.patch("ferryman.api.runs.holders", side_effect=stale_once)

    r = client.post(f"/pipelines/{p['id']}/runs")

    assert r.status_code == 409, r.text
    assert "paused" in r.json()["detail"]
    with Session(api_engine) as s:
        assert s.scalars(select(PipelineRun).where(PipelineRun.pipeline_id == uuid.UUID(p["id"]))).all() == []
