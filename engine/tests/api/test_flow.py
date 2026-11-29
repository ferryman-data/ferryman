import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import update
from sqlalchemy.orm import Session
from tests.api.conftest import login

from ferryman.api import flow as flow_service
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.tenant import Tenant
from ferryman.enums import DeleteStrategy, PipelineStatus, ReadStrategy, RunStatus, ScheduleType, WriteMode


def _pipeline(api_engine, tenant_id, name="orders", status=PipelineStatus.ACTIVE):
    with Session(api_engine) as s:
        src = Connection(
            is_source=True, id=uuid.uuid4(), tenant_id=tenant_id, name=f"{name}-src", connector="postgres", config={}
        )
        dst = Connection(
            is_destination=True,
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            name=f"{name}-dst",
            connector="postgres",
            config={},
        )
        s.add_all([src, dst])
        s.flush()
        p = Pipeline(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            name=name,
            source_config_id=src.id,
            destination_config_id=dst.id,
            stream=name,
            read_strategy=ReadStrategy.FULL_LOAD,
            primary_key_columns=["id"],
            write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE,
            schedule_type=ScheduleType.MANUAL,
            status=status,
        )
        s.add(p)
        s.commit()
        return p.id


def _runs(api_engine, tenant_id, pipeline_id, *runs):
    now = datetime.now(timezone.utc)
    with Session(api_engine) as s:
        for hours_ago, status, rows in runs:
            s.add(
                PipelineRun(
                    id=uuid.uuid4(),
                    tenant_id=tenant_id,
                    pipeline_id=pipeline_id,
                    status=status,
                    queued_at=now - timedelta(hours=hours_ago),
                    records_extracted=rows,
                )
            )
            s.flush()
        s.commit()


def _flow(client, window=None):
    response = client.get("/flow", params={"window": window} if window else None)
    assert response.status_code == 200, response.text
    return response.json()


def test_flow_requires_auth(client):
    assert client.get("/flow").status_code == 401


def test_flow_counts_rows_read_by_successful_runs_in_the_window(client, user, api_engine):
    pid = _pipeline(api_engine, user.tenant_id)
    _runs(
        api_engine,
        user.tenant_id,
        pid,
        (48, RunStatus.SUCCEEDED, 1000),  # before the last 24 hours
        (5, RunStatus.SUCCEEDED, 70),
        (3, RunStatus.FAILED, 999),  # partial, and read again by its retry
        (1, RunStatus.SUCCEEDED, 30),
    )
    login(client, user)
    [p] = _flow(client)["pipelines"]
    assert (p["rows"], p["succeeded_runs"]) == (100, 2)
    assert p["name"] == "orders" and p["status"] == "ACTIVE"
    assert p["last_run"]["status"] == "SUCCEEDED"
    assert (p["source_connection_name"], p["destination_connection_name"]) == ("orders-src", "orders-dst")
    assert (p["source_connector"], p["destination_connector"]) == ("postgres", "postgres")
    assert p["reads_from"]["table"] == "orders" and p["writes_to"]["table"] == "orders"

    [p] = _flow(client, "7d")["pipelines"]
    assert (p["rows"], p["succeeded_runs"]) == (1100, 3)


def test_flow_lists_a_pipeline_that_moved_nothing(client, user, api_engine):
    _pipeline(api_engine, user.tenant_id, status=PipelineStatus.PAUSED)
    login(client, user)
    [p] = _flow(client)["pipelines"]
    assert (p["rows"], p["succeeded_runs"], p["status"], p["last_run"]) == (0, 0, "PAUSED", None)


def test_flow_leaves_out_another_organizations_pipelines_and_runs(client, user, api_engine):
    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.commit()
        other_id = other.id
    theirs = _pipeline(api_engine, other_id, name="theirs")
    _runs(api_engine, other_id, theirs, (1, RunStatus.SUCCEEDED, 500))
    login(client, user)
    assert _flow(client)["pipelines"] == []


def test_flow_says_where_the_totals_start_only_inside_the_window(client, user, api_engine):
    pid = _pipeline(api_engine, user.tenant_id)
    _runs(api_engine, user.tenant_id, pid, (48, RunStatus.FAILED, None))
    login(client, user)
    body = _flow(client)
    assert body["window"] == "24h" and body["history_from"] is None
    started = datetime.fromisoformat(_flow(client, "7d")["history_from"])
    expected = datetime.now(timezone.utc) - timedelta(hours=48)
    assert abs(started - expected) < timedelta(minutes=1)
    since = datetime.fromisoformat(body["since"])
    assert abs(since - (datetime.now(timezone.utc) - timedelta(hours=24))) < timedelta(minutes=1)


def test_flow_refuses_another_window(client, user):
    login(client, user)
    assert client.get("/flow", params={"window": "1y"}).status_code == 422


def test_flow_counts_a_run_that_finishes_while_it_is_read(client, user, api_engine, monkeypatch):
    # A run reported as finished must have its rows in the totals: the page stops asking once
    # nothing is in flight, so rows missing then stay missing.
    pid = _pipeline(api_engine, user.tenant_id)
    _runs(api_engine, user.tenant_id, pid, (1, RunStatus.RUNNING, None))
    reads_latest = flow_service._latest_runs

    def finishing_meanwhile(session, ids):
        session.execute(
            update(PipelineRun)
            .where(PipelineRun.pipeline_id == pid)
            .values(status=RunStatus.SUCCEEDED, records_extracted=50)
        )
        session.flush()
        return reads_latest(session, ids)

    monkeypatch.setattr(flow_service, "_latest_runs", finishing_meanwhile)
    login(client, user)
    [p] = _flow(client)["pipelines"]
    assert p["last_run"]["status"] == "SUCCEEDED"
    assert (p["rows"], p["succeeded_runs"]) == (50, 1)


def test_flow_says_where_purging_stopped_though_an_idle_pipeline_keeps_an_older_run(client, user, api_engine):
    # Retention keeps each pipeline's latest run whatever its age: an idle pipeline's 40-day-old
    # run is no sign the last 30 days are all there.
    idle = _pipeline(api_engine, user.tenant_id, name="idle")
    _runs(api_engine, user.tenant_id, idle, (40 * 24, RunStatus.SUCCEEDED, 10))
    busy = _pipeline(api_engine, user.tenant_id, name="busy")
    _runs(
        api_engine,
        user.tenant_id,
        busy,
        (5 * 24, RunStatus.SUCCEEDED, 1),
        (3 * 24, RunStatus.SUCCEEDED, 1),
        (24, RunStatus.SUCCEEDED, 1),
    )
    login(client, user)
    started = datetime.fromisoformat(_flow(client, "30d")["history_from"])
    assert abs(started - (datetime.now(timezone.utc) - timedelta(days=5))) < timedelta(minutes=1)
    assert _flow(client, "24h")["history_from"] is None


def test_flow_names_the_job_a_pipeline_is_a_step_of(client, user, api_engine):
    login(client, user)
    in_job = _pipeline(api_engine, user.tenant_id, "orders")
    _pipeline(api_engine, user.tenant_id, "customers")
    with Session(api_engine) as s:
        s.execute(update(Pipeline).where(Pipeline.id == in_job).values(schedule_type=ScheduleType.MANUAL))
        s.commit()
    job = client.post("/jobs", json={"name": "nightly", "steps": [{"kind": "PIPELINE", "pipeline_id": str(in_job)}]})
    assert job.status_code == 201, job.text

    by_name = {p["name"]: p for p in _flow(client)["pipelines"]}
    assert by_name["orders"]["job"] == {"id": job.json()["id"], "name": "nightly"}
    assert by_name["customers"]["job"] is None
