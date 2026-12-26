import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.orm import Session

import ferryman.db.models  # noqa: F401  (registers every model)
from ferryman.api import pipelines as pipelines_service
from ferryman.api import restarts as restarts_service
from ferryman.api.principal import USER, Principal
from ferryman.api.routes import jobs as jobs_routes
from ferryman.api.schemas import JobCreate, RestartRequest
from ferryman.db.base import Base
from ferryman.db.models.connection import Connection
from ferryman.db.models.job import Job
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.db.models.tenant import Tenant
from ferryman.enums import (
    DeleteStrategy,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    WriteMode,
)
from ferryman.scheduler.service import SchedulerService
from ferryman.worker.cleanup import startup_cleanup


def _seed(engine):
    with Session(engine) as s:
        t = Tenant(id=uuid.uuid4(), name="t")
        conn = Connection(
            id=uuid.uuid4(), tenant_id=t.id, name="pg", connector="fake", config={}, is_source=True, is_destination=True
        )
        p = Pipeline(
            id=uuid.uuid4(),
            tenant_id=t.id,
            name="p",
            source_config_id=conn.id,
            destination_config_id=conn.id,
            stream="users",
            read_strategy=ReadStrategy.INCREMENTAL,
            read_config={"cursor_column": "u"},
            primary_key_columns=["id"],
            write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE,
            target_config={"table": "users_copy"},
            schedule_type=ScheduleType.MANUAL,
            status=PipelineStatus.ACTIVE,
        )
        retry = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=t.id,
            pipeline_id=p.id,
            status=RunStatus.QUEUED,
            attempt=2,
            scheduled_for=datetime.now(timezone.utc) + timedelta(hours=1),
        )
        for row in (t, conn, p, retry):
            s.add(row)
            s.flush()
        s.commit()
        return t.id, p.id


def test_a_delete_and_a_restart_cancel_a_waiting_retry_without_deadlocking(pg_config, mocker):
    # The delete canceled the waiting retry before its destination work, holding the run row while
    # it waited for the pipeline row; a restart holds the pipeline row and then cancels the same
    # retry: Postgres saw a deadlock and aborted one (Copilot's review of #170). The delete now
    # cancels it only under the pipeline's lock, as everything else does.
    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    Base.metadata.create_all(engine)
    tenant_id, pipeline_id = _seed(engine)

    holding, release = threading.Event(), threading.Event()

    def destination_work(*_args, **_kwargs):
        holding.set()
        assert release.wait(15), "the test never released the delete"
        return mocker.Mock()

    mocker.patch("ferryman.api.pipelines._connected_destination", side_effect=destination_work)
    mocker.patch("ferryman.api.pipelines.get_registry")
    outcome: dict = {}

    def delete():
        try:
            with Session(engine) as s:
                pipelines_service.delete_pipeline(s, None, tenant_id, pipeline_id)
        except BaseException as exc:  # reported through the assertions below
            outcome["delete"] = exc

    def restart():
        try:
            with Session(engine) as s:
                restarts_service.set_restart(
                    s, tenant_id, pipeline_id, RestartRequest.model_validate({"from": "start"})
                )
        except BaseException as exc:  # reported through the assertions below
            outcome["restart"] = exc

    deleter = threading.Thread(target=delete)
    deleter.start()
    restarter = threading.Thread(target=restart)
    try:
        assert holding.wait(15), outcome
        restarter.start()
        restarter.join(5)
    finally:
        release.set()
        deleter.join(15)
        if restarter.is_alive() or restarter.ident is not None:
            restarter.join(15)

    assert "delete" not in outcome, outcome.get("delete")
    assert "restart" not in outcome, outcome.get("restart")
    with Session(engine) as s:
        assert s.get(Pipeline, pipeline_id) is None
    engine.dispose()


@pytest.mark.parametrize("taker", ["sweep", "startup"])
def test_a_cancel_and_the_reclaim_of_a_dead_workers_run_do_not_deadlock(pg_config, mocker, taker):
    # The reclaim deleted the claim and then updated the run; a cancel updates the run and then
    # deletes the claim. Postgres aborted one of the two: a cancel answered with a 500.
    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    Base.metadata.create_all(engine)
    _seed(engine)
    with Session(engine) as s:
        run = s.scalars(sa.select(PipelineRun)).one()
        run_id = run.id
        run.status, run.worker_id, run.claim_token = RunStatus.RUNNING, "gone", uuid.uuid4()
        s.add(RunClaim(run_id=run_id, worker_id="gone", claimed_at=datetime.now(timezone.utc) - timedelta(hours=1)))
        s.commit()
    log = mocker.patch("ferryman.scheduler.service.log")
    outcome: dict = {}

    def reclaim():
        try:
            with Session(engine) as s:
                if taker == "sweep":
                    SchedulerService(s, stale_claim_threshold_seconds=60)._sweep_stale_claims()
                else:
                    startup_cleanup(s, "gone", grace_seconds=60)
        except BaseException as exc:  # reported through the assertions below
            outcome["reclaim"] = exc

    def waiting():
        with engine.connect() as c:
            return c.scalar(sa.text("SELECT count(*) FROM pg_locks WHERE NOT granted"))

    thread = threading.Thread(target=reclaim)
    with Session(engine) as canceling:
        canceling.execute(sa.update(PipelineRun).values(status=RunStatus.CANCELED, claim_token=None))
        thread.start()
        for _ in range(100):
            if waiting():
                break
            time.sleep(0.05)
        else:
            raise AssertionError("the reclaim never came to wait on the cancel")
        canceling.execute(sa.delete(RunClaim).where(RunClaim.run_id == run_id))
        canceling.commit()
    thread.join(15)

    assert outcome == {}
    log.exception.assert_not_called()
    with Session(engine) as s:
        assert s.get(PipelineRun, run_id).status == RunStatus.CANCELED
    engine.dispose()


def test_a_job_saved_while_its_sql_steps_connection_stops_being_a_destination_is_refused(pg_config):
    # The edit looks for SQL steps on the connection under its lock and found none; the save read
    # the connection as it was. Both committed: a step on a connection that takes no writes.
    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    Base.metadata.create_all(engine)
    tenant_id, _ = _seed(engine)
    with Session(engine) as s:
        connection_id = s.scalars(sa.select(Connection.id)).one()
    actor = Principal(
        kind=USER,
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        name="a@example.com",
        permissions=frozenset({"jobs:create", "jobs:sql", "connections:use"}),
    )
    step = {"kind": "SQL", "name": "refresh", "connection_id": str(connection_id), "statement": "SELECT 1"}
    outcome: dict = {}

    def save():
        try:
            with Session(engine) as s:
                jobs_routes.create_job(JobCreate.model_validate({"name": "j", "steps": [step]}), actor, s)
        except BaseException as exc:  # reported through the assertions below
            outcome["save"] = exc

    saver = threading.Thread(target=save)
    with Session(engine) as editing:
        editing.get(Connection, connection_id, with_for_update=True).is_destination = False
        editing.flush()
        saver.start()
        saver.join(1)
        assert saver.is_alive(), outcome
        editing.commit()
    saver.join(15)

    assert isinstance(outcome.get("save"), HTTPException) and "not a destination" in outcome["save"].detail
    with Session(engine) as s:
        assert s.scalar(sa.select(sa.func.count()).select_from(Job)) == 0
    engine.dispose()


def test_a_delete_and_the_sweep_of_a_claim_left_behind_do_not_deadlock(pg_config):
    # A claim outlives its run when the worker went silent after the run ended. The delete took
    # the claim and then the run; the sweep, and a worker's start, take the run and then the claim.
    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    Base.metadata.create_all(engine)
    _, pipeline_id = _seed(engine)
    with Session(engine) as s:
        run = s.scalars(sa.select(PipelineRun)).one()
        run_id = run.id
        run.status = RunStatus.SUCCEEDED
        s.add(RunClaim(run_id=run_id, worker_id="gone", claimed_at=datetime.now(timezone.utc) - timedelta(hours=1)))
        s.commit()
    outcome: dict = {}

    def delete():
        try:
            with Session(engine) as s:
                pipelines_service._delete_rows(s, s.get(Pipeline, pipeline_id))
        except BaseException as exc:  # reported through the assertions below
            outcome["delete"] = exc

    deleter = threading.Thread(target=delete)
    with Session(engine) as sweeping:
        sweeping.get(PipelineRun, run_id, with_for_update=True)
        deleter.start()
        deleter.join(1)
        assert deleter.is_alive(), outcome
        sweeping.execute(sa.delete(RunClaim).where(RunClaim.run_id == run_id))
        sweeping.commit()
    deleter.join(15)

    assert outcome == {}
    with Session(engine) as s:
        assert s.get(Pipeline, pipeline_id) is None
    engine.dispose()
