import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.orm import Session
from tests.api.conftest import login

from ferryman import jobs
from ferryman.api import jobs as svc
from ferryman.db.base import Base
from ferryman.db.models.audit import AuditEvent
from ferryman.db.models.connection import Connection
from ferryman.db.models.job import Job, JobRun, SqlStepRun
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.tenant import Tenant
from ferryman.enums import (
    CancelCause,
    ConnectionStatus,
    DeleteStrategy,
    JobRunStatus,
    JobStatus,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    WriteMode,
)

_ROUTES = [
    ("GET", "/jobs"),
    ("POST", "/jobs"),
    ("GET", "/jobs/{id}"),
    ("PATCH", "/jobs/{id}"),
    ("POST", "/jobs/{id}/pause"),
    ("POST", "/jobs/{id}/resume"),
    ("DELETE", "/jobs/{id}"),
    ("GET", "/jobs/{id}/runs"),
    ("POST", "/jobs/{id}/runs"),
    ("GET", "/job-runs/{id}"),
    ("POST", "/job-runs/{id}/retry"),
    ("POST", "/job-runs/{id}/cancel"),
]


def _connection(s, tenant_id, name, *, source=False, destination=False, connector="postgres", **more):
    row = Connection(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        name=name,
        connector=connector,
        config={},
        is_source=source,
        is_destination=destination,
        **more,
    )
    s.add(row)
    s.flush()
    return row


def _pipeline(s, tenant_id, name, source, destination, schedule=ScheduleType.MANUAL):
    row = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        name=name,
        source_config_id=source.id,
        destination_config_id=destination.id,
        stream=name,
        read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=schedule,
        schedule_config={"interval_seconds": 3600} if schedule == ScheduleType.FIXED_INTERVAL else None,
        status=PipelineStatus.ACTIVE,
    )
    s.add(row)
    s.flush()
    return row


@pytest.fixture
def seeded(api_engine, tenant):
    with Session(api_engine) as s:
        source = _connection(s, tenant.id, "app", source=True)
        warehouse = _connection(s, tenant.id, "warehouse", destination=True)
        orders = _pipeline(s, tenant.id, "orders", source, warehouse)
        customers = _pipeline(s, tenant.id, "customers", source, warehouse)
        hourly = _pipeline(s, tenant.id, "hourly", source, warehouse, ScheduleType.FIXED_INTERVAL)
        s.commit()
        return {
            "source": str(source.id),
            "warehouse": str(warehouse.id),
            "orders": str(orders.id),
            "customers": str(customers.id),
            "hourly": str(hourly.id),
        }


def _sql(seeded, statement="REFRESH MATERIALIZED VIEW daily", **more):
    return {"kind": "SQL", "name": "refresh", "connection_id": seeded["warehouse"], "statement": statement, **more}


def _body(seeded, **more):
    return {
        "name": "nightly",
        "steps": [
            {"kind": "PIPELINE", "pipeline_id": seeded["orders"]},
            {"kind": "PIPELINE", "pipeline_id": seeded["customers"]},
            _sql(seeded),
        ],
        **more,
    }


def _create(client, seeded, **more) -> dict:
    r = client.post("/jobs", json=_body(seeded, **more))
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.parametrize("method,path", _ROUTES)
def test_every_job_route_needs_a_login(client, method, path):
    assert client.request(method, path.format(id=uuid.uuid4())).status_code == 401


def test_a_job_is_created_with_its_steps_in_order(client, user, seeded):
    login(client, user)
    job = _create(client, seeded, description="orders, then customers, then the view")

    assert job["status"] == "ACTIVE"
    assert job["schedule_type"] == "MANUAL"
    assert [s["kind"] for s in job["steps"]] == ["PIPELINE", "PIPELINE", "SQL"]
    assert [s["pipeline_name"] for s in job["steps"][:2]] == ["orders", "customers"]
    assert job["steps"][0]["pipeline_status"] == "ACTIVE"
    assert job["steps"][2]["connection_name"] == "warehouse"
    assert job["steps"][2]["statement"] == "REFRESH MATERIALIZED VIEW daily"
    assert job["steps"][2]["max_retries"] == 0
    assert job["last_run"] is None and job["next_run_at"] is None
    assert job["usable"] is True
    # A job's own page gets its latest runs with it; the list leaves them out.
    assert job["recent_runs"] == []
    assert client.get("/jobs").json() == [{**job, "recent_runs": None}]
    assert client.get(f"/jobs/{job['id']}").json() == job


def test_a_pipeline_says_which_job_it_is_a_step_of(client, user, seeded):
    login(client, user)
    job = _create(client, seeded)

    assert client.get(f"/pipelines/{seeded['orders']}").json()["job"] == {"id": job["id"], "name": "nightly"}
    listed = {p["name"]: p["job"] for p in client.get("/pipelines").json()}
    assert listed["orders"] == {"id": job["id"], "name": "nightly"}
    assert listed["hourly"] is None


def test_a_name_is_taken_once(client, user, seeded):
    login(client, user)
    _create(client, seeded)
    r = client.post("/jobs", json={"name": "nightly", "steps": [_sql(seeded)]})
    assert r.status_code == 409
    assert "name" in r.json()["detail"]


def test_a_pipeline_with_a_schedule_of_its_own_is_refused(client, user, seeded):
    login(client, user)
    r = client.post("/jobs", json={"name": "j", "steps": [{"kind": "PIPELINE", "pipeline_id": seeded["hourly"]}]})
    assert r.status_code == 400
    assert "Manual" in r.json()["detail"]


def test_a_pipeline_is_a_step_once_and_of_one_job(client, user, seeded):
    login(client, user)
    step = {"kind": "PIPELINE", "pipeline_id": seeded["orders"]}
    twice = client.post("/jobs", json={"name": "j", "steps": [step, step]})
    assert twice.status_code == 400
    _create(client, seeded)
    again = client.post("/jobs", json={"name": "other", "steps": [step]})
    assert again.status_code == 409
    assert "nightly" in again.json()["detail"]


def test_an_unknown_pipeline_or_connection_is_refused(client, user, seeded):
    login(client, user)
    r = client.post("/jobs", json={"name": "j", "steps": [{"kind": "PIPELINE", "pipeline_id": str(uuid.uuid4())}]})
    assert r.status_code == 400
    r = client.post("/jobs", json={"name": "j", "steps": [{**_sql(seeded), "connection_id": str(uuid.uuid4())}]})
    assert r.status_code == 400


def test_a_sql_step_runs_only_on_a_destination_that_runs_sql(client, user, seeded, api_engine):
    with Session(api_engine) as s:
        lake = _connection(s, user.tenant_id, "lake", destination=True, connector="azureblob")
        s.commit()
        lake_id = str(lake.id)
    login(client, user)
    on_source = client.post("/jobs", json={"name": "j", "steps": [{**_sql(seeded), "connection_id": seeded["source"]}]})
    assert on_source.status_code == 400
    assert "not a destination" in on_source.json()["detail"]
    on_lake = client.post("/jobs", json={"name": "j", "steps": [{**_sql(seeded), "connection_id": lake_id}]})
    assert on_lake.status_code == 400
    assert "doesn't run SQL" in on_lake.json()["detail"]


@pytest.mark.parametrize(
    "step",
    [
        {"kind": "PIPELINE"},
        {"kind": "PIPELINE", "pipeline_id": str(uuid.uuid4()), "statement": "SELECT 1"},
        {"kind": "PIPELINE", "pipeline_id": str(uuid.uuid4()), "max_retries": 2},
        {"kind": "SQL", "name": "x", "statement": "SELECT 1"},
        {"kind": "SQL", "name": "x", "connection_id": str(uuid.uuid4()), "statement": "   "},
        {"kind": "SQL", "name": "x", "connection_id": str(uuid.uuid4()), "statement": "SELECT 1", "max_retries": 11},
        {"kind": "WEBHOOK"},
    ],
)
def test_a_malformed_step_is_a_422(client, user, step):
    login(client, user)
    assert client.post("/jobs", json={"name": "j", "steps": [step]}).status_code == 422


def test_a_job_needs_a_step(client, user):
    login(client, user)
    assert client.post("/jobs", json={"name": "j", "steps": []}).status_code == 422


def test_a_job_never_runs_to_an_sla(client, user, seeded):
    login(client, user)
    r = client.post("/jobs", json=_body(seeded, schedule_type="SLA_DRIVEN", schedule_config={"sla_seconds": 3600}))
    assert r.status_code == 400
    assert "SLA" in r.json()["detail"]


def test_a_schedule_is_checked_as_a_pipelines_is(client, user, seeded):
    login(client, user)
    short = client.post(
        "/jobs", json=_body(seeded, schedule_type="FIXED_INTERVAL", schedule_config={"interval_seconds": 5})
    )
    assert short.status_code == 400
    job = _create(client, seeded, schedule_type="FIXED_INTERVAL", schedule_config={"interval_seconds": 3600})
    assert job["next_run_at"] is not None
    timed = client.patch(
        f"/jobs/{job['id']}",
        json={"schedule_type": "TIME_OF_DAY", "schedule_config": {"times": ["02:00"], "time_zone": "UTC"}},
    )
    assert timed.status_code == 200, timed.text
    assert timed.json()["schedule_type"] == "TIME_OF_DAY"


def test_a_member_builds_a_job_of_pipelines_but_writes_no_sql(client, member, seeded):
    login(client, member)
    pipelines_only = {"name": "copies", "steps": [{"kind": "PIPELINE", "pipeline_id": seeded["orders"]}]}
    made = client.post("/jobs", json=pipelines_only)
    assert made.status_code == 201, made.text

    refused = client.post("/jobs", json={"name": "sql", "steps": [_sql(seeded)]})
    assert refused.status_code == 403
    assert "jobs:sql" in refused.json()["detail"]
    added = client.patch(f"/jobs/{made.json()['id']}", json={"steps": [*pipelines_only["steps"], _sql(seeded)]})
    assert added.status_code == 403


def test_a_member_reorders_and_runs_a_job_whose_sql_someone_else_wrote(new_client, user, member, seeded):
    admin = new_client()
    login(admin, user)
    job = _create(admin, seeded)
    client = new_client()
    login(client, member)

    steps = [_sql(seeded), *_body(seeded)["steps"][:2]]
    moved = client.patch(f"/jobs/{job['id']}", json={"steps": steps})
    assert moved.status_code == 200, moved.text
    assert [s["kind"] for s in moved.json()["steps"]] == ["SQL", "PIPELINE", "PIPELINE"]

    changed = client.patch(f"/jobs/{job['id']}", json={"steps": [_sql(seeded, "DROP TABLE orders")]})
    assert changed.status_code == 403
    assert client.post(f"/jobs/{job['id']}/runs").status_code == 201
    assert client.delete(f"/jobs/{job['id']}").status_code == 403


def test_a_member_gives_someone_elses_sql_no_more_retries_than_its_author_did(new_client, user, member, seeded):
    # A retry runs the SQL once more, and only its author can say that is safe.
    admin = new_client()
    login(admin, user)
    body = _body(seeded)
    body["steps"][2] = _sql(seeded, max_retries=2)
    job = admin.post("/jobs", json=body).json()
    client = new_client()
    login(client, member)

    def save(retries):
        steps = [*body["steps"][:2], _sql(seeded, max_retries=retries)]
        return client.patch(f"/jobs/{job['id']}", json={"steps": steps})

    raised = save(3)
    assert raised.status_code == 403
    assert "jobs:sql" in raised.json()["detail"]
    assert save(2).status_code == 200
    assert save(1).status_code == 200
    assert save(2).status_code == 403


def test_a_sql_steps_error_is_shown_only_to_someone_who_may_use_its_connection(
    new_client, user, member, seeded, api_engine
):
    # The database's words can quote a row: a team's restriction of the connection covers them.
    admin = new_client()
    login(admin, user)
    job = admin.post("/jobs", json={"name": "report", "steps": [_sql(seeded)]}).json()
    run = admin.post(f"/jobs/{job['id']}/runs").json()
    with Session(api_engine) as s:
        attempt = s.scalar(sa.select(SqlStepRun).where(SqlStepRun.job_run_id == uuid.UUID(run["id"])))
        attempt.status = RunStatus.FAILED
        attempt.error_message = "Key (email)=(alice@corp.test) already exists."
        s.get(Connection, uuid.UUID(seeded["warehouse"])).access_teams = []
        s.commit()
    client = new_client()
    login(client, member)

    def attempts(who):
        return who.get(f"/job-runs/{run['id']}").json()["steps"][0]["attempts"]

    assert attempts(admin)[0]["error_message"] == "Key (email)=(alice@corp.test) already exists."
    assert attempts(admin)[0]["error_hidden"] is False
    assert attempts(client)[0]["error_message"] is None
    assert attempts(client)[0]["error_hidden"] is True
    assert "alice" not in client.get(f"/jobs/{job['id']}/runs").text
    assert "alice" not in client.get("/jobs").text


def test_a_sql_steps_error_is_shown_to_nobody_once_its_connection_is_gone(client, user, seeded, api_engine):
    # A run keeps the steps it was queued with, and its attempts outlive the connection: nothing
    # is left to say who could use it.
    login(client, user)
    job = client.post("/jobs", json={"name": "report", "steps": [_sql(seeded)]}).json()
    run = client.post(f"/jobs/{job['id']}/runs").json()
    with Session(api_engine) as s:
        attempt = s.scalar(sa.select(SqlStepRun).where(SqlStepRun.job_run_id == uuid.UUID(run["id"])))
        attempt.status = RunStatus.FAILED
        attempt.error_message = "Key (email)=(alice@corp.test) already exists."
        stored = s.get(JobRun, uuid.UUID(run["id"]))
        stored.steps = [{**stored.steps[0], "connection_id": str(uuid.uuid4())}]
        s.commit()

    attempt = client.get(f"/job-runs/{run['id']}").json()["steps"][0]["attempts"][0]
    assert attempt["error_message"] is None and attempt["error_hidden"] is True


def test_a_step_held_by_a_paused_connection_says_what_it_waits_on(client, user, seeded, api_engine):
    login(client, user)
    job = client.post("/jobs", json={"name": "report", "steps": [_sql(seeded)]}).json()
    run = client.post(f"/jobs/{job['id']}/runs").json()
    assert run["steps"][0]["waiting_on"] is None
    with Session(api_engine) as s:
        s.get(Connection, uuid.UUID(seeded["warehouse"])).status = ConnectionStatus.PAUSED
        s.commit()

    step = client.get(f"/job-runs/{run['id']}").json()["steps"][0]
    assert step["waiting_on"] == "Connection warehouse is paused"


@pytest.mark.parametrize("state", [ConnectionStatus.PAUSED, ConnectionStatus.DISABLED])
@pytest.mark.parametrize("which", ["source", "warehouse"])
def test_a_job_a_connection_holds_says_so_and_starts_no_run(client, user, seeded, api_engine, state, which):
    login(client, user)
    job = _create(client, seeded, schedule_type="FIXED_INTERVAL", schedule_config={"interval_seconds": 3600})
    assert job["held_by"] is None and job["next_run_at"] is not None
    failed = client.post(f"/jobs/{job['id']}/runs").json()
    client.post(f"/job-runs/{failed['id']}/cancel")
    with Session(api_engine) as s:
        s.get(Connection, uuid.UUID(seeded[which])).status = state
        s.commit()

    name = "app" if which == "source" else "warehouse"
    held = {"connection_id": seeded[which], "connection_name": name, "state": state.value}
    one = client.get(f"/jobs/{job['id']}").json()
    assert (one["held_by"], one["next_run_at"], one["status"]) == (held, None, "ACTIVE")
    assert client.get("/jobs").json()[0]["held_by"] == held

    back = "resumed" if state == ConnectionStatus.PAUSED else "enabled"
    reason = f"{name} is {state.value.lower()}: nothing runs through it until it is {back}."
    for refused in (
        client.post(f"/jobs/{job['id']}/runs"),
        client.post(f"/jobs/{job['id']}/runs", json={"from_step": 2}),
        client.post(f"/job-runs/{failed['id']}/retry"),
    ):
        assert (refused.status_code, refused.json()["detail"]) == (409, reason)
    assert client.get(f"/jobs/{job['id']}/runs").json()["total"] == 1


def test_a_disabled_connection_holds_a_job_before_a_paused_one(client, user, seeded, api_engine):
    login(client, user)
    job = _create(client, seeded)
    with Session(api_engine) as s:
        s.get(Connection, uuid.UUID(seeded["source"])).status = ConnectionStatus.PAUSED
        s.get(Connection, uuid.UUID(seeded["warehouse"])).status = ConnectionStatus.DISABLED
        s.commit()
    assert client.get(f"/jobs/{job['id']}").json()["held_by"]["connection_name"] == "warehouse"


def test_a_step_paused_between_attempts_beside_another_says_it_waits_only_with_retries_left(
    client, user, seeded, api_engine
):
    login(client, user)
    steps = [
        {"kind": "PIPELINE", "pipeline_id": seeded["orders"]},
        {"kind": "PIPELINE", "pipeline_id": seeded["customers"], "with_previous": True},
    ]
    job = client.post("/jobs", json={"name": "loads", "steps": steps}).json()
    run = client.post(f"/jobs/{job['id']}/runs").json()

    def waits(max_retries):
        with Session(api_engine) as s:
            orders = s.get(Pipeline, uuid.UUID(seeded["orders"]))
            orders.status, orders.max_retries = PipelineStatus.PAUSED, max_retries
            for attempt in s.scalars(sa.select(PipelineRun).where(PipelineRun.pipeline_id == orders.id)):
                attempt.status = RunStatus.FAILED
            s.commit()
        return [step["waiting_on"] for step in client.get(f"/job-runs/{run['id']}").json()["steps"]]

    assert waits(1) == ["Its pipeline is paused", None]
    assert waits(0) == [None, None]


def test_a_job_through_a_connection_the_caller_may_not_use_is_seen_but_not_changed(
    new_client, user, member, seeded, api_engine
):
    admin = new_client()
    login(admin, user)
    job = _create(admin, seeded)
    with Session(api_engine) as s:
        s.get(Connection, uuid.UUID(seeded["warehouse"])).access_teams = []
        s.commit()
    client = new_client()
    login(client, member)

    assert client.get(f"/jobs/{job['id']}").json()["usable"] is False
    assert client.post(f"/jobs/{job['id']}/runs").status_code == 403
    assert client.post(f"/jobs/{job['id']}/pause").status_code == 403
    assert client.patch(f"/jobs/{job['id']}", json={"name": "mine"}).status_code == 403
    other = {"name": "other", "steps": [{"kind": "PIPELINE", "pipeline_id": seeded["hourly"]}]}
    assert client.post("/jobs", json=other).status_code == 403


def test_run_now_queues_the_first_step_at_once(client, user, seeded, api_engine):
    login(client, user)
    job = _create(client, seeded)

    r = client.post(f"/jobs/{job['id']}/runs")
    assert r.status_code == 201, r.text
    run = r.json()
    assert run["status"] == "RUNNING"
    assert run["current_step"] == 1
    assert run["job_name"] == "nightly"
    assert [s["status"] for s in run["steps"]] == ["QUEUED", "PENDING", "PENDING"]
    attempt = run["steps"][0]["attempts"][0]
    assert attempt["attempt"] == 1 and attempt["status"] == "QUEUED"
    with Session(api_engine) as s:
        queued = s.scalars(sa.select(PipelineRun)).one()
        assert str(queued.id) == attempt["run_id"]
        assert str(queued.pipeline_id) == seeded["orders"]
        assert queued.scheduled_for is None

    # The pipeline's run names its job, on the Runs page and by id.
    shown = client.get(f"/runs/{attempt['run_id']}").json()
    assert shown["job_run_id"] == run["id"]
    assert shown["job"] == {"id": job["id"], "name": "nightly"}
    assert client.get(f"/jobs/{job['id']}").json()["last_run"]["status"] == "RUNNING"

    again = client.post(f"/jobs/{job['id']}/runs")
    assert again.status_code == 409
    page = client.get(f"/jobs/{job['id']}/runs").json()
    assert page["total"] == 1
    assert page["items"][0] == client.get(f"/job-runs/{run['id']}").json()


def test_a_run_keeps_the_steps_it_was_queued_with(client, user, seeded):
    login(client, user)
    job = _create(client, seeded)
    run = client.post(f"/jobs/{job['id']}/runs").json()

    edited = client.patch(f"/jobs/{job['id']}", json={"steps": [_sql(seeded, "SELECT 2")]})
    assert edited.status_code == 200, edited.text
    assert len(client.get(f"/job-runs/{run['id']}").json()["steps"]) == 3


def test_canceling_a_job_run_cancels_the_step_it_is_on(client, user, seeded, api_engine):
    login(client, user)
    job = _create(client, seeded)
    run = client.post(f"/jobs/{job['id']}/runs").json()

    r = client.post(f"/job-runs/{run['id']}/cancel")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "CANCELED"
    assert out["current_step"] is None
    assert out["error_message"] == "Canceled by a@b.com"
    assert [s["status"] for s in out["steps"]] == ["CANCELED", "NOT_RUN", "NOT_RUN"]
    with Session(api_engine) as s:
        assert s.scalars(sa.select(PipelineRun.status)).one() == RunStatus.CANCELED
    assert client.post(f"/job-runs/{run['id']}/cancel").status_code == 409
    assert client.post(f"/jobs/{job['id']}/runs").status_code == 201


def test_canceling_a_job_run_cancels_its_sql_step(client, user, seeded, api_engine):
    login(client, user)
    r = client.post("/jobs", json={"name": "sql", "steps": [_sql(seeded)]})
    job = r.json()
    run = client.post(f"/jobs/{job['id']}/runs").json()
    assert run["steps"][0]["status"] == "QUEUED"
    assert run["steps"][0]["attempts"][0]["run_id"] is None

    out = client.post(f"/job-runs/{run['id']}/cancel").json()
    assert out["steps"][0]["status"] == "CANCELED"
    with Session(api_engine) as s:
        assert s.scalars(sa.select(SqlStepRun.status)).one() == RunStatus.CANCELED


def test_pause_and_resume(client, user, seeded):
    login(client, user)
    job = _create(client, seeded, schedule_type="FIXED_INTERVAL", schedule_config={"interval_seconds": 3600})

    paused = client.post(f"/jobs/{job['id']}/pause").json()
    assert paused["status"] == "PAUSED"
    assert paused["next_run_at"] is None
    assert client.post(f"/jobs/{job['id']}/pause").status_code == 200
    # As a paused pipeline: it still runs when asked.
    assert client.post(f"/jobs/{job['id']}/runs").status_code == 201
    resumed = client.post(f"/jobs/{job['id']}/resume").json()
    assert resumed["status"] == "ACTIVE"


def test_a_job_with_a_run_in_progress_is_not_deleted(client, user, seeded, api_engine):
    login(client, user)
    job = _create(client, seeded)
    run = client.post(f"/jobs/{job['id']}/runs").json()

    assert client.delete(f"/jobs/{job['id']}").status_code == 409
    client.post(f"/job-runs/{run['id']}/cancel")
    assert client.delete(f"/jobs/{job['id']}").status_code == 204

    assert client.get(f"/jobs/{job['id']}").status_code == 404
    with Session(api_engine) as s:
        # Its pipelines and their runs stay, no longer a job's.
        kept = s.scalars(sa.select(PipelineRun)).one()
        assert (kept.job_run_id, kept.job_deleted) == (None, True)
        assert s.scalar(sa.select(sa.func.count()).select_from(JobRun)) == 0
    assert client.get(f"/pipelines/{seeded['orders']}").json()["job"] is None


def test_a_jobs_step_keeps_a_manual_schedule_and_is_not_deleted(client, user, seeded):
    login(client, user)
    _create(client, seeded)

    scheduled = client.patch(
        f"/pipelines/{seeded['orders']}",
        json={"schedule_type": "FIXED_INTERVAL", "schedule_config": {"interval_seconds": 3600}},
    )
    assert scheduled.status_code == 409
    assert "nightly" in scheduled.json()["detail"]
    assert client.patch(f"/pipelines/{seeded['orders']}", json={"description": "still fine"}).status_code == 200
    deleted = client.delete(f"/pipelines/{seeded['orders']}")
    assert deleted.status_code == 409
    assert client.get(f"/pipelines/{seeded['orders']}").json()["status"] == "ACTIVE"


def test_a_connection_a_sql_step_runs_on_is_not_deleted_or_made_a_source_only(client, user, seeded, api_engine):
    with Session(api_engine) as s:
        marts = _connection(s, user.tenant_id, "marts", source=True, destination=True)
        s.commit()
        marts_id = str(marts.id)
    login(client, user)
    made = client.post("/jobs", json={"name": "sql", "steps": [{**_sql(seeded), "connection_id": marts_id}]})
    assert made.status_code == 201, made.text

    deleted = client.delete(f"/connections/{marts_id}")
    assert deleted.status_code == 409
    assert "sql" in deleted.json()["detail"]
    narrowed = client.patch(f"/connections/{marts_id}", json={"name": "marts", "config": {}, "roles": ["source"]})
    assert narrowed.status_code == 409


def test_a_sql_step_is_not_added_on_a_disabled_connection(client, user, seeded, api_engine):
    with Session(api_engine) as s:
        s.get(Connection, uuid.UUID(seeded["warehouse"])).status = ConnectionStatus.DISABLED
        s.commit()
    login(client, user)
    assert client.post("/jobs", json={"name": "sql", "steps": [_sql(seeded)]}).status_code == 409


def test_a_job_with_a_sql_step_on_a_disabled_connection_can_still_be_edited(client, user, seeded, api_engine):
    login(client, user)
    job = _create(client, seeded)
    with Session(api_engine) as s:
        s.get(Connection, uuid.UUID(seeded["warehouse"])).status = ConnectionStatus.DISABLED
        s.commit()

    kept = [_sql(seeded, max_retries=0), {"kind": "PIPELINE", "pipeline_id": seeded["orders"]}]
    assert client.patch(f"/jobs/{job['id']}", json={"steps": kept}).status_code == 200
    assert client.patch(f"/jobs/{job['id']}", json={"steps": [*kept, _sql(seeded)]}).status_code == 409


def test_a_sql_steps_last_retry_waits_at_most_a_day_as_a_pipelines_does(client, user, seeded):
    login(client, user)
    step = _sql(seeded, max_retries=10, retry_delay_seconds=3600)
    r = client.post("/jobs", json={"name": "sql", "steps": [step]})
    assert r.status_code == 400 and "24 hours" in r.json()["detail"]
    step["retry_delay_seconds"] = 60
    assert client.post("/jobs", json={"name": "sql", "steps": [step]}).status_code == 201


def test_the_audit_log_keeps_the_sql_and_who_ran_what(client, user, seeded, api_engine):
    login(client, user)
    job = _create(client, seeded)
    client.patch(f"/jobs/{job['id']}", json={"steps": [_sql(seeded, "SELECT 2")]})
    client.patch(f"/jobs/{job['id']}", json={"name": "renamed"})
    run = client.post(f"/jobs/{job['id']}/runs").json()
    client.post(f"/job-runs/{run['id']}/cancel")
    client.post(f"/jobs/{job['id']}/pause")
    client.post(f"/jobs/{job['id']}/resume")
    client.delete(f"/jobs/{job['id']}")

    with Session(api_engine) as s:
        events = list(
            s.scalars(sa.select(AuditEvent).where(AuditEvent.action.like("job%")).order_by(AuditEvent.created_at))
        )
    by_action = {e.action: e for e in events}
    assert set(by_action) == {
        "job.create",
        "job.update",
        "job_run.trigger",
        "job_run.cancel",
        "job.pause",
        "job.resume",
        "job.delete",
    }
    assert by_action["job.create"].detail["steps"][2]["statement"] == "REFRESH MATERIALIZED VIEW daily"
    updates = [e.detail for e in events if e.action == "job.update"]
    assert updates[0]["steps"] == [
        {"kind": "SQL", "name": "refresh", "connection": "warehouse", "statement": "SELECT 2"}
    ]
    assert updates[1] == {"fields": ["name"]}
    assert by_action["job_run.trigger"].detail == {"job_id": job["id"]}

    shown = client.get("/audit?action=job.create").json()["items"][0]
    assert shown["target_exists"] is False


def test_another_organizations_jobs_are_not_found(new_client, user, seeded, api_engine):
    from tests.api.conftest import new_user

    from ferryman.api.security import hash_password
    from ferryman.enums import UserRole

    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.flush()
        new_user(s, tenant_id=other.id, email="x@other.com", password_hash=hash_password("pw"), role=UserRole.ADMIN)
        s.commit()
    owner = new_client()
    login(owner, user)
    job = _create(owner, seeded)
    run = owner.post(f"/jobs/{job['id']}/runs").json()

    from types import SimpleNamespace

    intruder = new_client()
    login(intruder, SimpleNamespace(email="x@other.com", password="pw"))
    assert intruder.get("/jobs").json() == []
    for method, path in _ROUTES[2:9]:
        assert intruder.request(method, path.format(id=job["id"]), json={}).status_code == 404, path
    assert intruder.get(f"/job-runs/{run['id']}").status_code == 404
    assert intruder.post(f"/job-runs/{run['id']}/cancel").status_code == 404
    # Nor made from the owner's pipelines and connections.
    assert intruder.post("/jobs", json=_body(seeded)).status_code == 400
    assert owner.get(f"/job-runs/{run['id']}").json()["status"] == "RUNNING"


def test_a_member_cannot_run_someone_elses_sql_once_more_by_repeating_its_step(new_client, user, member, seeded):
    admin = new_client()
    login(admin, user)
    job = _create(admin, seeded)
    client = new_client()
    login(client, member)

    twice = client.patch(f"/jobs/{job['id']}", json={"steps": [_sql(seeded), _sql(seeded)]})
    assert twice.status_code == 403
    assert "jobs:sql" in twice.json()["detail"]
    assert admin.patch(f"/jobs/{job['id']}", json={"steps": [_sql(seeded), _sql(seeded)]}).status_code == 200
    assert client.patch(f"/jobs/{job['id']}", json={"steps": [_sql(seeded)]}).status_code == 200


def test_canceling_a_run_needs_the_connections_of_the_steps_it_was_queued_with(
    new_client, user, member, seeded, api_engine, tenant
):
    with Session(api_engine) as s:
        mart = _connection(s, tenant.id, "mart", destination=True)
        s.commit()
        mart_id = str(mart.id)
    admin = new_client()
    login(admin, user)
    step = {"kind": "SQL", "name": "rebuild", "connection_id": mart_id, "statement": "CALL rebuild()"}
    job = admin.post("/jobs", json={"name": "mart", "steps": [step]}).json()
    run = admin.post(f"/jobs/{job['id']}/runs").json()
    pipelines_only = [{"kind": "PIPELINE", "pipeline_id": seeded["orders"]}]
    assert admin.patch(f"/jobs/{job['id']}", json={"steps": pipelines_only}).status_code == 200
    with Session(api_engine) as s:
        s.get(Connection, uuid.UUID(mart_id)).access_teams = []
        s.commit()
    client = new_client()
    login(client, member)

    # The job's own steps are ones the member may use; the run's are not, and each says so.
    assert client.get(f"/jobs/{job['id']}").json()["usable"] is True
    assert client.get(f"/job-runs/{run['id']}").json()["usable"] is False
    assert client.get(f"/jobs/{job['id']}/runs").json()["items"][0]["usable"] is False
    assert admin.get(f"/job-runs/{run['id']}").json()["usable"] is True
    assert client.post(f"/job-runs/{run['id']}/cancel").status_code == 403
    assert admin.post(f"/job-runs/{run['id']}/cancel").status_code == 200


def test_a_failed_step_of_a_job_run_that_ended_promises_no_retry(client, user, seeded, api_engine):
    login(client, user)
    job = _create(client, seeded)
    run = client.post(f"/jobs/{job['id']}/runs").json()
    with Session(api_engine) as s:
        step = s.scalars(sa.select(PipelineRun).where(PipelineRun.job_run_id == uuid.UUID(run["id"]))).one()
        step.status = RunStatus.FAILED
        step.error_message = "RuntimeError: boom"
        s.commit()
        step_id = str(step.id)

    assert client.get(f"/runs/{step_id}").json()["retry"] == "pending"
    assert client.get(f"/pipelines/{seeded['orders']}").json()["next_run"] is None

    with Session(api_engine) as s:
        s.get(JobRun, uuid.UUID(run["id"])).status = JobRunStatus.FAILED
        s.commit()
    assert client.get(f"/runs/{step_id}").json()["retry"] is None

    # And none once the job is gone, whose going took what named the job run.
    assert client.delete(f"/jobs/{job['id']}").status_code == 204
    assert client.get(f"/runs/{step_id}").json()["retry"] is None
    assert client.get(f"/pipelines/{seeded['orders']}").json()["next_run"] is None


@pytest.mark.parametrize("ended", [JobRunStatus.FAILED, JobRunStatus.CANCELED])
def test_the_step_a_run_ended_on_keeps_its_status_once_its_attempts_are_purged(client, user, seeded, api_engine, ended):
    login(client, user)
    job = _create(client, seeded)
    run = client.post(f"/jobs/{job['id']}/runs").json()
    with Session(api_engine) as s:
        s.get(JobRun, uuid.UUID(run["id"])).status = ended
        s.execute(sa.delete(PipelineRun).where(PipelineRun.job_run_id == uuid.UUID(run["id"])))
        s.commit()

    steps = client.get(f"/job-runs/{run['id']}").json()["steps"]
    assert [step["status"] for step in steps] == [ended.value, "NOT_RUN", "NOT_RUN"]
    assert steps[0]["attempts"] == []


def test_a_trigger_beside_a_run_the_scheduler_is_ending_answers_without_waiting(live_pg):
    # On Postgres, where the locks are real: the scheduler has ended the run and not committed.
    # An insert of another run would wait on that row with the job's locked, which the scheduler
    # needs for its alert.
    url = sa.URL.create(
        "postgresql+psycopg2",
        username=live_pg["user"],
        password=live_pg["password"],
        host=live_pg["host"],
        port=live_pg["port"],
        database=live_pg["dbname"],
    )
    engine = sa.create_engine(url)
    try:
        Base.metadata.create_all(engine)
        tenant_id, job_id, run_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        with Session(engine) as s:
            s.add(Tenant(id=tenant_id, name="acme"))
            s.flush()
            s.add(
                Job(
                    id=job_id,
                    tenant_id=tenant_id,
                    name="nightly",
                    schedule_type=ScheduleType.MANUAL,
                    schedule_config={},
                    status=JobStatus.ACTIVE,
                )
            )
            s.flush()
            s.add(
                JobRun(id=run_id, tenant_id=tenant_id, job_id=job_id, status=JobRunStatus.RUNNING, steps=[], position=0)
            )
            s.commit()
        with Session(engine) as scheduler, Session(engine) as api:
            scheduler.execute(sa.update(JobRun).where(JobRun.id == run_id).values(status=JobRunStatus.FAILED))
            api.execute(sa.text("SET lock_timeout = '2s'"))
            with pytest.raises(HTTPException) as refused:
                svc.trigger_run(api, SimpleNamespace(tenant_id=tenant_id), job_id)
            assert refused.value.status_code == 409
            scheduler.rollback()
    finally:
        engine.dispose()


def _beside(seeded):
    steps = _body(seeded)["steps"]
    return [steps[0], {**steps[1], "with_previous": True}, {**steps[2], "with_previous": True}]


def test_steps_are_kept_beside_the_one_before_them_and_start_together(client, user, seeded):
    login(client, user)
    job = _create(client, seeded, steps=_beside(seeded))
    assert [s["with_previous"] for s in job["steps"]] == [False, True, True]

    run = client.post(f"/jobs/{job['id']}/runs").json()
    assert run["current_step"] == 1
    assert [(s["with_previous"], s["status"]) for s in run["steps"]] == [
        (False, "QUEUED"),
        (True, "QUEUED"),
        (True, "QUEUED"),
    ]

    apart = client.patch(f"/jobs/{job['id']}", json={"steps": _body(seeded)["steps"]})
    assert [s["with_previous"] for s in apart.json()["steps"]] == [False, False, False]


def test_the_first_step_has_none_to_run_beside(client, user, seeded):
    login(client, user)
    steps = _body(seeded)["steps"]
    r = client.post("/jobs", json={"name": "j", "steps": [{**steps[0], "with_previous": True}, steps[1]]})
    assert (r.status_code, r.json()["detail"]) == (400, "The first step has no step before it to run beside")


def test_a_member_joins_and_parts_steps_whose_sql_someone_else_wrote(new_client, user, member, seeded):
    admin = new_client()
    login(admin, user)
    job = _create(admin, seeded)

    client = new_client()
    login(client, member)
    joined = client.patch(f"/jobs/{job['id']}", json={"steps": _beside(seeded)})
    assert joined.status_code == 200, joined.text


def test_steps_side_by_side_share_how_the_run_ended_once_their_attempts_are_purged(client, user, seeded, api_engine):
    login(client, user)
    job = _create(client, seeded, steps=[*_beside(seeded)[:2], _sql(seeded)])
    run = client.post(f"/jobs/{job['id']}/runs").json()
    with Session(api_engine) as s:
        s.get(JobRun, uuid.UUID(run["id"])).status = JobRunStatus.FAILED
        s.execute(sa.delete(PipelineRun).where(PipelineRun.job_run_id == uuid.UUID(run["id"])))
        s.commit()

    steps = client.get(f"/job-runs/{run['id']}").json()["steps"]
    assert [step["status"] for step in steps] == ["FAILED", "FAILED", "NOT_RUN"]


def test_a_step_that_never_started_beside_the_one_that_failed_is_not_run(client, user, seeded, api_engine):
    login(client, user)
    job = _create(client, seeded, steps=[*_beside(seeded)[:2], _sql(seeded)])
    second = uuid.UUID(job["steps"][1]["pipeline_id"])
    with Session(api_engine) as s:
        s.get(Pipeline, second).status = PipelineStatus.PAUSED
        s.get(Pipeline, uuid.UUID(job["steps"][0]["pipeline_id"])).max_retries = 0
        s.commit()
    run = client.post(f"/jobs/{job['id']}/runs").json()
    with Session(api_engine) as s:
        first = s.scalars(sa.select(PipelineRun).where(PipelineRun.job_run_id == uuid.UUID(run["id"]))).one()
        first.status, first.completed_at, first.error_message = RunStatus.FAILED, datetime.now(timezone.utc), "boom"
        s.commit()
        jobs.advance(s, uuid.UUID(run["id"]))
        s.commit()

    ended = client.get(f"/job-runs/{run['id']}").json()
    assert ended["status"] == "FAILED"
    assert [step["status"] for step in ended["steps"]] == ["FAILED", "NOT_RUN", "NOT_RUN"]
    assert ended["steps"][1]["attempts"] == []

    with Session(api_engine) as s:
        s.execute(sa.delete(PipelineRun).where(PipelineRun.job_run_id == uuid.UUID(run["id"])))
        s.commit()
    purged = client.get(f"/job-runs/{run['id']}").json()["steps"]
    assert [step["status"] for step in purged] == ["FAILED", "NOT_RUN", "NOT_RUN"]


def test_run_now_is_refused_while_a_job_is_about_to_run_the_pipeline(client, user, seeded):
    login(client, user)
    job = _create(client, seeded)
    client.post(f"/jobs/{job['id']}/runs")
    refused = client.post(f"/pipelines/{seeded['orders']}/runs")
    assert refused.status_code == 409
    assert refused.json()["detail"] == (
        "The job 'nightly' is about to run this pipeline. Cancel that job run to run the pipeline by hand."
    )


def test_pausing_a_pipeline_holds_the_retry_its_job_run_was_waiting_for(client, user, seeded, api_engine):
    login(client, user)
    job = _create(client, seeded)
    run = client.post(f"/jobs/{job['id']}/runs").json()
    with Session(api_engine) as s:
        s.get(Pipeline, uuid.UUID(seeded["orders"])).max_retries = 1
        step = s.scalars(sa.select(PipelineRun).where(PipelineRun.job_run_id == uuid.UUID(run["id"]))).one()
        step.status, step.completed_at = RunStatus.FAILED, datetime.now(timezone.utc)
        s.commit()
        jobs.advance(s, uuid.UUID(run["id"]))
        s.commit()

    assert client.post(f"/pipelines/{seeded['orders']}/pause").status_code == 200
    with Session(api_engine) as s:
        retry = s.scalars(sa.select(PipelineRun).where(PipelineRun.attempt == 2)).one()
        assert (retry.status, retry.cancel_cause) == (RunStatus.CANCELED, CancelCause.PAUSE)
        jobs.advance(s, uuid.UUID(run["id"]))
        s.commit()

    after = client.get(f"/job-runs/{run['id']}").json()
    assert (after["status"], after["steps"][0]["waiting_on"]) == ("RUNNING", "Its pipeline is paused")


_PAUSED_STEP = (
    "The job 'nightly' is waiting to run this pipeline, which is paused. "
    "Resume the pipeline, or cancel that job run to run the pipeline by hand."
)


def test_run_now_is_refused_while_a_pause_holds_the_retry_a_job_run_owes(client, user, seeded, api_engine):
    login(client, user)
    job = _create(client, seeded)
    run = client.post(f"/jobs/{job['id']}/runs").json()
    with Session(api_engine) as s:
        s.get(Pipeline, uuid.UUID(seeded["orders"])).max_retries = 1
        step = s.scalars(sa.select(PipelineRun).where(PipelineRun.job_run_id == uuid.UUID(run["id"]))).one()
        step.status, step.completed_at = RunStatus.FAILED, datetime.now(timezone.utc)
        s.commit()
        jobs.advance(s, uuid.UUID(run["id"]))
        s.commit()
    assert client.post(f"/pipelines/{seeded['orders']}/pause").status_code == 200

    refused = client.post(f"/pipelines/{seeded['orders']}/runs")
    assert (refused.status_code, refused.json()["detail"]) == (409, _PAUSED_STEP)
    with Session(api_engine) as s:
        assert s.scalars(sa.select(PipelineRun.status).order_by(PipelineRun.attempt)).all() == [
            RunStatus.FAILED,
            RunStatus.CANCELED,
        ]

    assert client.post(f"/pipelines/{seeded['orders']}/resume").status_code == 200
    with Session(api_engine) as s:
        jobs.advance(s, uuid.UUID(run["id"]))
        s.commit()
        again = s.scalars(sa.select(PipelineRun).where(PipelineRun.status == RunStatus.QUEUED)).all()
        assert [(r.attempt, r.job_run_id) for r in again] == [(2, uuid.UUID(run["id"]))]


def test_run_now_is_refused_while_a_job_run_waits_to_start_a_paused_pipeline(client, user, seeded, api_engine):
    login(client, user)
    job = _create(client, seeded)
    with Session(api_engine) as s:
        s.get(Pipeline, uuid.UUID(seeded["orders"])).status = PipelineStatus.PAUSED
        s.commit()
    run = client.post(f"/jobs/{job['id']}/runs").json()

    refused = client.post(f"/pipelines/{seeded['orders']}/runs")
    assert (refused.status_code, refused.json()["detail"]) == (409, _PAUSED_STEP)

    assert client.post(f"/job-runs/{run['id']}/cancel").status_code == 200
    assert client.post(f"/pipelines/{seeded['orders']}/runs").status_code == 201


def test_run_now_is_allowed_for_a_step_its_job_run_has_not_reached_or_has_finished(client, user, seeded, api_engine):
    login(client, user)
    job = _create(client, seeded)
    run = client.post(f"/jobs/{job['id']}/runs").json()
    assert client.post(f"/pipelines/{seeded['customers']}/runs").status_code == 201

    with Session(api_engine) as s:
        s.execute(sa.update(PipelineRun).values(status=RunStatus.SUCCEEDED, completed_at=datetime.now(timezone.utc)))
        s.commit()
        jobs.advance(s, uuid.UUID(run["id"]))
        s.commit()
    assert client.get(f"/job-runs/{run['id']}").json()["current_step"] == 2
    assert client.post(f"/pipelines/{seeded['orders']}/runs").status_code == 201


def test_a_job_run_waiting_on_a_paused_pipeline_says_since_when(client, user, seeded, api_engine):
    login(client, user)
    job = _create(client, seeded)
    with Session(api_engine) as s:
        s.get(Pipeline, uuid.UUID(seeded["orders"])).status = PipelineStatus.PAUSED
        s.commit()
    run = client.post(f"/jobs/{job['id']}/runs").json()
    assert run["status"] == "RUNNING"
    assert run["waiting_since"] is not None
    assert run["steps"][0]["waiting_on"] == "Its pipeline is paused"
    assert client.get(f"/jobs/{job['id']}").json()["last_run"]["waiting_since"] == run["waiting_since"]


def _fail_at(api_engine, run, pipeline_id):
    # The run ended FAILED on that pipeline's step, the steps before it done, as the scheduler
    # leaves it.
    with Session(api_engine) as s:
        row = s.get(JobRun, uuid.UUID(run["id"]))
        at = next(i for i, step in enumerate(row.steps) if step.get("pipeline_id") == pipeline_id)
        while row.steps[at]["with_previous"]:
            at -= 1
        row.position = at
        for attempt in s.scalars(sa.select(PipelineRun).where(PipelineRun.job_run_id == row.id)):
            failed = str(attempt.pipeline_id) == pipeline_id
            attempt.status = RunStatus.FAILED if failed else RunStatus.SUCCEEDED
            attempt.attempt = 4 if failed else 1
        row.status = JobRunStatus.FAILED
        row.error_message = "Step failed"
        s.commit()


def test_a_run_from_a_step_leaves_out_the_steps_before_it(client, user, seeded, api_engine):
    login(client, user)
    job = _create(client, seeded)

    r = client.post(f"/jobs/{job['id']}/runs", json={"from_step": 2})
    assert r.status_code == 201, r.text
    run = r.json()
    assert (run["start_step"], run["current_step"], run["retry_of"]) == (2, 2, None)
    assert [s["status"] for s in run["steps"]] == ["SKIPPED", "QUEUED", "PENDING"]
    with Session(api_engine) as s:
        assert [str(p) for p in s.scalars(sa.select(PipelineRun.pipeline_id))] == [seeded["customers"]]
        event = s.scalars(sa.select(AuditEvent).where(AuditEvent.action == "job_run.trigger")).one()
        assert event.detail == {"job_id": job["id"], "from_step": 2}
        # A job run has no name of its own: the log names its job.
        assert event.target_name == job["name"]


def test_a_run_starts_only_from_a_step_the_job_has_that_starts_its_group(client, user, seeded):
    login(client, user)
    job = _create(client, seeded, steps=_beside(seeded))

    assert client.post(f"/jobs/{job['id']}/runs", json={"from_step": 4}).status_code == 400
    beside = client.post(f"/jobs/{job['id']}/runs", json={"from_step": 2})
    assert beside.status_code == 400
    assert "beside the step before it" in beside.json()["detail"]
    assert client.post(f"/jobs/{job['id']}/runs", json={"from_step": 0}).status_code == 422
    assert client.get(f"/jobs/{job['id']}/runs").json()["total"] == 0


def test_a_failed_run_is_retried_from_the_step_it_stopped_at(client, user, seeded, api_engine):
    login(client, user)
    job = _create(client, seeded)
    run = client.post(f"/jobs/{job['id']}/runs").json()
    assert run["can_retry"] is False
    assert run["retry_step"] is None
    assert client.post(f"/job-runs/{run['id']}/retry").status_code == 409
    with Session(api_engine) as s:
        s.add(
            PipelineRun(
                tenant_id=s.get(JobRun, uuid.UUID(run["id"])).tenant_id,
                pipeline_id=uuid.UUID(seeded["customers"]),
                job_run_id=uuid.UUID(run["id"]),
                status=RunStatus.QUEUED,
                attempt=1,
            )
        )
        s.commit()
    _fail_at(api_engine, run, seeded["customers"])
    failed = client.get(f"/job-runs/{run['id']}").json()
    assert failed["can_retry"] is True

    r = client.post(f"/job-runs/{run['id']}/retry")
    # The step the page was told a retry begins at is the one it began at.
    assert failed["retry_step"] == r.json()["start_step"]
    assert r.status_code == 201, r.text
    again = r.json()
    assert again["id"] != run["id"]
    assert (again["retry_of"], again["start_step"], again["current_step"]) == (run["id"], 2, 2)
    assert [s["status"] for s in again["steps"]] == ["SKIPPED", "QUEUED", "PENDING"]
    assert again["steps"][1]["attempts"][0]["attempt"] == 1
    # The run it retried is no longer the job's latest.
    assert client.get(f"/job-runs/{run['id']}").json()["can_retry"] is False
    with Session(api_engine) as s:
        event = s.scalars(sa.select(AuditEvent).where(AuditEvent.action == "job_run.retry")).one()
        assert event.detail == {"job_id": job["id"], "retry_of": run["id"], "from_step": 2}
        assert event.target_name == job["name"]


def test_a_retry_leaves_out_the_steps_beside_the_failed_one_that_had_finished(client, user, seeded, api_engine):
    login(client, user)
    job = _create(client, seeded, steps=_beside(seeded))
    run = client.post(f"/jobs/{job['id']}/runs").json()
    with Session(api_engine) as s:
        s.execute(sa.update(SqlStepRun).values(status=RunStatus.SUCCEEDED))
        s.commit()
    _fail_at(api_engine, run, seeded["customers"])

    again = client.post(f"/job-runs/{run['id']}/retry").json()
    assert again["start_step"] == 1
    assert [s["status"] for s in again["steps"]] == ["SKIPPED", "QUEUED", "SKIPPED"]
    with Session(api_engine) as s:
        assert s.scalar(sa.select(sa.func.count()).select_from(SqlStepRun)) == 1

    # A retry of the retry still leaves them out.
    client.post(f"/job-runs/{again['id']}/cancel")
    third = client.post(f"/job-runs/{again['id']}/retry").json()
    assert [s["status"] for s in third["steps"]] == ["SKIPPED", "QUEUED", "SKIPPED"]


def test_a_retry_runs_the_jobs_sql_as_it_is_now(client, user, seeded, api_engine):
    login(client, user)
    job = client.post("/jobs", json={"name": "sql", "steps": [_sql(seeded, "SELEC 1")]}).json()
    run = client.post(f"/jobs/{job['id']}/runs").json()
    client.post(f"/job-runs/{run['id']}/cancel")
    assert client.patch(f"/jobs/{job['id']}", json={"steps": [_sql(seeded, "SELECT 1")]}).status_code == 200

    again = client.post(f"/job-runs/{run['id']}/retry").json()
    assert again["steps"][0]["statement"] == "SELECT 1"
    assert client.get(f"/job-runs/{run['id']}").json()["steps"][0]["statement"] == "SELEC 1"


def test_a_run_is_not_retried_once_the_jobs_steps_are_other_steps(client, user, seeded):
    login(client, user)
    job = _create(client, seeded)
    run = client.post(f"/jobs/{job['id']}/runs").json()
    client.post(f"/job-runs/{run['id']}/cancel")
    steps = _body(seeded)["steps"]
    assert client.patch(f"/jobs/{job['id']}", json={"steps": [steps[1], steps[0], steps[2]]}).status_code == 200

    assert client.get(f"/job-runs/{run['id']}").json()["can_retry"] is False
    refused = client.post(f"/job-runs/{run['id']}/retry")
    assert refused.status_code == 409
    assert "steps have changed" in refused.json()["detail"]


def test_a_run_is_not_retried_once_two_sql_steps_have_changed_places(client, user, seeded):
    # Both are SQL with no pipeline: only their names tell them apart, and a retry at the old
    # position would run the one that had succeeded.
    login(client, user)
    steps = [_sql(seeded, "SELECT 1", name="first"), _sql(seeded, "SELECT 2", name="second")]
    job = client.post("/jobs", json={"name": "sql", "steps": steps}).json()
    run = client.post(f"/jobs/{job['id']}/runs").json()
    client.post(f"/job-runs/{run['id']}/cancel")
    assert client.patch(f"/jobs/{job['id']}", json={"steps": steps[::-1]}).status_code == 200

    assert client.get(f"/job-runs/{run['id']}").json()["can_retry"] is False
    assert client.post(f"/job-runs/{run['id']}/retry").status_code == 409


def test_a_run_is_not_retried_while_two_sql_steps_share_a_name(client, user, seeded):
    login(client, user)
    steps = [_sql(seeded, "SELECT 1"), _sql(seeded, "SELECT 2")]
    job = client.post("/jobs", json={"name": "sql", "steps": steps}).json()
    run = client.post(f"/jobs/{job['id']}/runs").json()
    client.post(f"/job-runs/{run['id']}/cancel")
    assert client.patch(f"/jobs/{job['id']}", json={"steps": steps[::-1]}).status_code == 200

    assert client.get(f"/job-runs/{run['id']}").json()["can_retry"] is False
    assert client.post(f"/job-runs/{run['id']}/retry").status_code == 409


def test_a_step_left_out_of_a_retry_waits_on_nothing(client, user, seeded, api_engine):
    login(client, user)
    job = _create(client, seeded, steps=_beside(seeded))
    run = client.post(f"/jobs/{job['id']}/runs").json()
    with Session(api_engine) as s:
        s.execute(sa.update(SqlStepRun).values(status=RunStatus.SUCCEEDED))
        s.commit()
    _fail_at(api_engine, run, seeded["customers"])
    again = client.post(f"/job-runs/{run['id']}/retry").json()
    with Session(api_engine) as s:
        s.execute(
            sa.update(Pipeline).where(Pipeline.id == uuid.UUID(seeded["orders"])).values(status=PipelineStatus.PAUSED)
        )
        s.commit()

    steps = client.get(f"/job-runs/{again['id']}").json()["steps"]
    assert [(s["status"], s["waiting_on"]) for s in steps if s["status"] == "SKIPPED"] == [("SKIPPED", None)] * 2


def test_only_a_jobs_latest_run_is_retried(client, user, seeded):
    login(client, user)
    job = _create(client, seeded)
    first = client.post(f"/jobs/{job['id']}/runs").json()
    client.post(f"/job-runs/{first['id']}/cancel")
    second = client.post(f"/jobs/{job['id']}/runs").json()
    client.post(f"/job-runs/{second['id']}/cancel")

    refused = client.post(f"/job-runs/{first['id']}/retry")
    assert refused.status_code == 409
    assert "has run since" in refused.json()["detail"]
    assert client.post(f"/job-runs/{uuid.uuid4()}/retry").status_code == 404


def test_a_retry_needs_the_connections_the_job_acts_through(new_client, user, member, seeded, api_engine):
    admin = new_client()
    login(admin, user)
    job = _create(admin, seeded)
    run = admin.post(f"/jobs/{job['id']}/runs").json()
    admin.post(f"/job-runs/{run['id']}/cancel")
    with Session(api_engine) as s:
        s.get(Connection, uuid.UUID(seeded["warehouse"])).access_teams = []
        s.commit()

    other = new_client()
    login(other, member)
    assert other.post(f"/job-runs/{run['id']}/retry").status_code == 403
    assert other.post(f"/jobs/{job['id']}/runs", json={"from_step": 2}).status_code == 403


def test_a_jobs_page_gets_where_its_pipelines_read_and_write_and_its_latest_runs(client, user, seeded, api_engine):
    login(client, user)
    job = _create(client, seeded)
    step = client.get(f"/jobs/{job['id']}").json()["steps"][0]
    assert step["reads_from"]["table"] and step["writes_to"]["table"]
    assert (step["source_connection_name"], step["destination_connection_name"]) == ("app", "warehouse")
    assert client.get("/jobs").json()[0]["recent_runs"] is None

    run = client.post(f"/jobs/{job['id']}/runs").json()
    assert run["steps"][0]["writes_to"] == step["writes_to"]
    assert run["steps"][2].get("writes_to") is None
    with Session(api_engine) as s:
        attempt = s.scalars(sa.select(PipelineRun)).one()
        attempt.records_extracted, attempt.records_written = 12, 10
        s.commit()
    # The Runs page narrowed to this job run's steps.
    listed = client.get(f"/runs?job_run_id={run['id']}").json()
    assert (listed["total"], listed["items"][0]["job_run_id"]) == (1, run["id"])
    assert client.get(f"/runs?job_run_id={uuid.uuid4()}").json()["total"] == 0
    shown = client.get(f"/job-runs/{run['id']}").json()["steps"][0]["attempts"][0]
    assert (shown["rows_read"], shown["rows_written"], shown["rows_affected"]) == (12, 10, None)

    client.post(f"/job-runs/{run['id']}/cancel")
    page = client.get(f"/jobs/{job['id']}").json()
    assert [(r["id"], r["status"]) for r in page["recent_runs"]] == [(run["id"], "CANCELED")]
    assert page["failing_since"] is None


def test_a_step_keeps_how_it_ended_when_only_its_failed_attempt_is_purged(client, user, seeded, api_engine):
    # Retention keeps a capped step's earlier successful part for its checkpoint, and can purge
    # the part that failed after it: what is left of the attempts then says Succeeded.
    login(client, user)
    job = _create(client, seeded, steps=[*_beside(seeded)[:2], _sql(seeded)])
    first_id = uuid.UUID(job["steps"][0]["pipeline_id"])
    with Session(api_engine) as s:
        s.get(Pipeline, first_id).max_retries = 0
        s.get(Pipeline, uuid.UUID(job["steps"][1]["pipeline_id"])).max_retries = 0
        s.commit()
    run = client.post(f"/jobs/{job['id']}/runs").json()
    run_id = uuid.UUID(run["id"])
    now = datetime.now(timezone.utc)
    with Session(api_engine) as s:
        for attempt in s.scalars(sa.select(PipelineRun).where(PipelineRun.job_run_id == run_id)):
            if attempt.pipeline_id == first_id:
                attempt.status, attempt.completed_at, attempt.error_message = RunStatus.FAILED, now, "boom"
                earlier = PipelineRun(
                    id=uuid.uuid4(),
                    tenant_id=attempt.tenant_id,
                    pipeline_id=first_id,
                    job_run_id=run_id,
                    status=RunStatus.SUCCEEDED,
                    attempt=1,
                    queued_at=now - timedelta(minutes=5),
                    completed_at=now - timedelta(minutes=4),
                )
                failed = attempt.id
            else:
                attempt.status, attempt.completed_at = RunStatus.SUCCEEDED, now
        s.add(earlier)
        s.commit()
        jobs.advance(s, run_id)
        s.commit()

    def statuses():
        return [step["status"] for step in client.get(f"/job-runs/{run['id']}").json()["steps"]]

    assert statuses() == ["FAILED", "SUCCEEDED", "NOT_RUN"]
    with Session(api_engine) as s:
        s.execute(sa.delete(PipelineRun).where(PipelineRun.id == failed))
        s.commit()
    assert statuses() == ["FAILED", "SUCCEEDED", "NOT_RUN"]


_DAY = {"name": "day", "type": "DATE", "default": None}
_LIMIT = {"name": "limit", "type": "INTEGER", "default": 100}
_PARAMETERS_SQL = (
    'DELETE FROM daily WHERE day = {{ params.day }} AND n < {{ params.limit }} + {{ steps["orders"].rows_written }}'
)


def _with_parameters(seeded, **more):
    return {
        "name": "nightly",
        "steps": [{"kind": "PIPELINE", "pipeline_id": seeded["orders"]}, _sql(seeded, _PARAMETERS_SQL)],
        "parameters": [_DAY, _LIMIT],
        **more,
    }


def test_a_job_keeps_its_parameters_and_a_run_is_given_values_for_them(client, user, seeded, api_engine):
    login(client, user)
    r = client.post("/jobs", json=_with_parameters(seeded))
    assert r.status_code == 201, r.text
    job = r.json()
    assert job["parameters"] == [_DAY, {"name": "limit", "type": "INTEGER", "default": "100"}]
    assert client.get("/jobs").json()[0]["parameters"] == job["parameters"]

    run = client.post(f"/jobs/{job['id']}/runs", json={"parameters": {"day": "2026-11-30"}})
    assert run.status_code == 201, run.text
    assert run.json()["parameters"] == [
        {"name": "day", "type": "DATE", "value": "2026-11-30"},
        {"name": "limit", "type": "INTEGER", "value": "100"},
    ]
    with Session(api_engine) as s:
        made = s.scalars(sa.select(AuditEvent).where(AuditEvent.action == "job.create")).one()
        assert made.detail["parameters"] == job["parameters"]
        # Which parameters a run was given, never what they were.
        event = s.scalars(sa.select(AuditEvent).where(AuditEvent.action == "job_run.trigger")).one()
        assert event.detail == {"job_id": job["id"], "parameters": ["day"]}


@pytest.mark.parametrize(
    ("given", "said"),
    [
        ({"day": "tomorrow"}, "Parameter day must be a date"),
        ({"limit": "many"}, "Parameter limit must be a whole number"),
        ({"other": 1}, "The job has no parameter named other."),
    ],
)
def test_a_run_is_refused_a_value_that_is_not_one_of_its_parameters(client, user, seeded, given, said):
    login(client, user)
    job = client.post("/jobs", json=_with_parameters(seeded)).json()
    r = client.post(f"/jobs/{job['id']}/runs", json={"parameters": given})
    assert r.status_code == 400
    assert said in r.json()["detail"]
    assert client.get(f"/jobs/{job['id']}/runs").json()["total"] == 0


@pytest.mark.parametrize(
    ("parameters_sent", "statement", "said"),
    [
        ([], "SELECT {{ params.day }}", "the job has no parameter named day"),
        ([_DAY], 'SELECT {{ steps["customers"].rows_read }}', 'no step named "customers"'),
        ([_DAY], 'SELECT {{ steps["refresh"].rows_affected }}', "has not finished when this step starts"),
        ([_DAY], "SELECT {{ params.day.year }}", "is not a parameter"),
    ],
)
def test_a_job_whose_sql_names_a_parameter_it_has_not_got_is_not_saved(
    client, user, seeded, parameters_sent, statement, said
):
    login(client, user)
    body = _with_parameters(seeded, parameters=parameters_sent)
    body["steps"][1] = _sql(seeded, statement)
    r = client.post("/jobs", json=body)
    assert r.status_code == 400
    assert said in r.json()["detail"]
    assert r.json()["detail"].startswith("Step 2 (refresh): ")


@pytest.mark.parametrize(
    "parameters_sent",
    [
        [{"name": "Day", "type": "DATE"}],
        [{"name": "day", "type": "DAY"}],
        [{"name": "day", "type": "DATE", "default": "tomorrow"}],
        [_DAY, _DAY],
        [{"name": f"p{n}", "type": "TEXT"} for n in range(21)],
    ],
)
def test_a_malformed_parameter_is_a_422(client, user, seeded, parameters_sent):
    login(client, user)
    assert client.post("/jobs", json=_with_parameters(seeded, parameters=parameters_sent)).status_code == 422


def test_a_parameter_a_step_names_is_not_taken_away_under_it(client, user, seeded):
    login(client, user)
    job = client.post("/jobs", json=_with_parameters(seeded)).json()
    r = client.patch(f"/jobs/{job['id']}", json={"parameters": [_DAY]})
    assert r.status_code == 400
    assert "no parameter named limit" in r.json()["detail"]
    kept = client.patch(f"/jobs/{job['id']}", json={"parameters": [_LIMIT, _DAY, {"name": "more", "type": "TEXT"}]})
    assert kept.status_code == 200, kept.text
    assert [p["name"] for p in kept.json()["parameters"]] == ["limit", "day", "more"]


def test_a_member_runs_with_a_value_of_their_own_but_defines_no_parameter(new_client, user, member, seeded):
    admin = new_client()
    login(admin, user)
    job = admin.post("/jobs", json=_with_parameters(seeded)).json()

    theirs = new_client()
    login(theirs, member)
    # The list as it is stored changes nothing, so it asks for nothing.
    same = theirs.patch(f"/jobs/{job['id']}", json={"description": "x", "parameters": job["parameters"]})
    assert same.status_code == 200, same.text
    for changed in (
        [_DAY, {**_LIMIT, "default": 5}],
        [_DAY, {**_LIMIT, "type": "NUMBER"}],
        [_DAY, _LIMIT, _DAY | {"name": "x"}],
    ):
        refused = theirs.patch(f"/jobs/{job['id']}", json={"parameters": changed})
        assert refused.status_code == 403, changed
        assert "jobs:sql" in refused.json()["detail"]
    made = theirs.post(
        "/jobs",
        json={
            "name": "theirs",
            "steps": [{"kind": "PIPELINE", "pipeline_id": seeded["customers"]}],
            "parameters": [_DAY],
        },
    )
    assert made.status_code == 403

    run = theirs.post(f"/jobs/{job['id']}/runs", json={"parameters": {"limit": 5}})
    assert run.status_code == 201, run.text
    assert run.json()["parameters"][1] == {"name": "limit", "type": "INTEGER", "value": "5"}


def test_a_run_from_a_step_is_refused_when_it_would_skip_a_step_whose_value_it_needs(client, user, seeded):
    login(client, user)
    job = client.post("/jobs", json=_with_parameters(seeded)).json()
    r = client.post(f"/jobs/{job['id']}/runs", json={"from_step": 2})
    assert r.status_code == 409
    assert r.json()["detail"] == (
        'Step 2 (refresh) uses {{ steps["orders"].rows_written }}, a value of step 1 (orders), '
        "which this run would not run. Start at step 1 or before it."
    )
    assert client.post(f"/jobs/{job['id']}/runs", json={"from_step": 1}).status_code == 201


def test_a_run_is_refused_once_a_pipeline_a_step_names_has_another_name(client, user, seeded, api_engine):
    login(client, user)
    job = client.post("/jobs", json=_with_parameters(seeded)).json()
    with Session(api_engine) as s:
        s.get(Pipeline, uuid.UUID(seeded["orders"])).name = "orders v2"
        s.commit()
    r = client.post(f"/jobs/{job['id']}/runs")
    assert r.status_code == 409
    assert 'the job has no step named "orders"' in r.json()["detail"]


def test_a_retry_has_the_values_of_the_run_it_retries(client, user, seeded, api_engine):
    login(client, user)
    job = client.post("/jobs", json=_with_parameters(seeded)).json()
    run = client.post(f"/jobs/{job['id']}/runs", json={"parameters": {"day": "2026-11-30", "limit": 7}}).json()
    produced = {"rows_read": 3, "rows_written": 3}
    with Session(api_engine) as s:
        row = s.get(JobRun, uuid.UUID(run["id"]))
        for attempt in s.scalars(sa.select(PipelineRun).where(PipelineRun.job_run_id == row.id)):
            attempt.status = RunStatus.SUCCEEDED
        row.position, row.outputs = 1, {"0": produced}
        s.add(
            SqlStepRun(
                tenant_id=row.tenant_id,
                job_run_id=row.id,
                position=1,
                connection_id=uuid.UUID(seeded["warehouse"]),
                status=RunStatus.CONFIG_ERROR,
                parameters={"params.day": {"type": "DATE", "value": "2026-11-30"}},
            )
        )
        row.status = JobRunStatus.FAILED
        s.commit()
    failed = client.get(f"/job-runs/{run['id']}").json()
    assert failed["steps"][1]["attempts"][0]["parameters"] == [
        {"name": "params.day", "type": "DATE", "value": "2026-11-30"}
    ]
    assert failed["steps"][0]["attempts"][0]["parameters"] is None

    # The job's own default has changed since, and a parameter has another type: the retry takes
    # the first run's value only where the parameter is still the one it was.
    edited = client.patch(
        f"/jobs/{job['id']}",
        json={"parameters": [{**_DAY, "default": "2026-01-01"}, {"name": "limit", "type": "NUMBER", "default": 1.5}]},
    )
    assert edited.status_code == 200, edited.text
    again = client.post(f"/job-runs/{run['id']}/retry")
    assert again.status_code == 201, again.text
    assert again.json()["parameters"] == [
        {"name": "day", "type": "DATE", "value": "2026-11-30"},
        {"name": "limit", "type": "NUMBER", "value": "1.5"},
    ]
    with Session(api_engine) as s:
        assert s.get(JobRun, uuid.UUID(again.json()["id"])).outputs == {"0": produced}


def test_a_run_from_before_values_were_kept_is_not_retried_past_a_step_whose_value_it_needs(
    client, user, seeded, api_engine
):
    login(client, user)
    job = client.post("/jobs", json=_with_parameters(seeded)).json()
    run = client.post(f"/jobs/{job['id']}/runs").json()
    with Session(api_engine) as s:
        row = s.get(JobRun, uuid.UUID(run["id"]))
        for attempt in s.scalars(sa.select(PipelineRun).where(PipelineRun.job_run_id == row.id)):
            attempt.status = RunStatus.SUCCEEDED
        row.position, row.status = 1, JobRunStatus.FAILED
        s.commit()
    # What the run says of itself is what a retry would answer.
    assert client.get(f"/job-runs/{run['id']}").json()["can_retry"] is False
    r = client.post(f"/job-runs/{run['id']}/retry")
    assert r.status_code == 409
    assert "which this run would not run" in r.json()["detail"]


@pytest.mark.parametrize("refusal", ["no access", "no jobs:sql"])
def test_a_save_that_is_refused_locks_no_connection(client, user, seeded, api_engine, monkeypatch, refusal):
    # It waited on, and held up, edits of connections its caller can't use.
    login(client, user)
    if refusal == "no access":
        with Session(api_engine) as s:
            s.get(Connection, uuid.UUID(seeded["warehouse"])).access_teams = []
            s.commit()
        monkeypatch.setattr("ferryman.api.connection_access.in_a_team", lambda *_: False)
    else:

        def refuse(_actor):
            raise HTTPException(status_code=403, detail="Missing permission: jobs:sql")

        monkeypatch.setattr("ferryman.api.routes.jobs._require_sql", refuse)
    locked = []

    def spy(state):
        if state.is_select and state.statement._for_update_arg is not None:
            locked.append(state.statement)

    sa.event.listen(Session, "do_orm_execute", spy)
    try:
        r = client.post("/jobs", json={"name": "sql", "steps": [_sql(seeded)]})
    finally:
        sa.event.remove(Session, "do_orm_execute", spy)

    assert r.status_code == 403 and locked == []
