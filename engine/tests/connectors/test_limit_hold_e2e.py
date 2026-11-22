import threading
import time
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import psycopg2
import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

import ferryman.db.models  # noqa: F401  (registers every model)
from ferryman import run_limits
from ferryman.api.runs import cancel_run
from ferryman.connectors.destinations.postgres import PostgresDestination
from ferryman.connectors.registry import ConnectorRegistry
from ferryman.connectors.sources.postgres import PostgresSource
from ferryman.db.base import Base
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.db.models.tenant import Tenant
from ferryman.enums import DeleteStrategy, PipelineStatus, ReadStrategy, RunStatus, ScheduleType, WriteMode
from ferryman.worker import executor as executor_module
from ferryman.worker.executor import RunExecutor

# A canceled run's hold on its place under a connection's limit (#478), against a real database
# with a call that is really blocked: the control plane is a file (the heartbeat has a thread and a
# connection of its own), the source and destination are Postgres, and the run's read waits on a
# table lock another session holds. What is checked is the order: the place is held for as long as
# the run's sessions exist on the server, and given up only once they are gone.


@pytest.fixture
def control_plane(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'cp.db'}")
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


def _sessions(pg_config, but=()):
    # The server's sessions on this database, other than the test's own.
    conn = psycopg2.connect(**pg_config)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT pid, wait_event_type FROM pg_stat_activity "
                "WHERE datname = current_database() AND pid <> pg_backend_pid() AND backend_type = 'client backend'"
            )
            return [(pid, waiting) for pid, waiting in cur.fetchall() if pid not in but]
    finally:
        conn.close()


def _until(what, seconds=20.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = what()
        if found:
            return found
        time.sleep(0.05)
    raise AssertionError("never happened")


def _blocked_run(pg_config, control_plane):
    # A run whose read of src.users waits on a lock `blocker` holds, on a source limited to one
    # run at once, with another pipeline's run queued behind it.
    setup = psycopg2.connect(**pg_config)
    setup.autocommit = True
    with setup.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.users (id int PRIMARY KEY, name text)")
        cur.execute("INSERT INTO src.users VALUES (1, 'Alice'), (2, 'Bob')")
    setup.close()

    token = uuid.uuid4()
    with Session(control_plane) as s:
        tenant = Tenant(id=uuid.uuid4(), name="t")
        source = Connection(
            is_source=True,
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name="src",
            connector="postgres",
            config={**pg_config, "schema": "src"},
            max_concurrent_runs=1,
        )
        destination = Connection(
            is_destination=True,
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name="dst",
            connector="postgres",
            config={**pg_config, "schema": "dst"},
        )
        s.add(tenant)
        s.flush()
        s.add_all([source, destination])
        s.flush()
        pipelines = []
        for name in ("blocked", "waiting"):
            p = Pipeline(
                id=uuid.uuid4(),
                tenant_id=tenant.id,
                name=name,
                source_config_id=source.id,
                destination_config_id=destination.id,
                stream="users",
                read_strategy=ReadStrategy.FULL_LOAD,
                primary_key_columns=["id"],
                write_mode=WriteMode.MERGE,
                delete_strategy=DeleteStrategy.IGNORE,
                target_config={"table": f"users_{name}"},
                schedule_type=ScheduleType.MANUAL,
                status=PipelineStatus.ACTIVE,
            )
            s.add(p)
            s.flush()
            pipelines.append(p.id)
        run = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipelines[0],
            status=RunStatus.CLAIMED,
            claim_token=token,
            queued_at=datetime.now(timezone.utc),
            worker_id="w0",
        )
        s.add(run)
        s.flush()
        s.add(RunClaim(run_id=run.id, worker_id="w0"))
        s.commit()
        ids = SimpleNamespace(tenant=tenant.id, run=run.id, waiting_pipeline=pipelines[1], token=token)

    blocker = psycopg2.connect(**pg_config)
    with blocker.cursor() as cur:
        cur.execute("LOCK TABLE src.users IN ACCESS EXCLUSIVE MODE")
    ours = {blocker.get_backend_pid()}

    registry = ConnectorRegistry()
    registry.register_source(PostgresSource)
    registry.register_destination(PostgresDestination)
    outcome: dict = {}

    def execute():
        try:
            with Session(control_plane) as s:
                RunExecutor(
                    session=s,
                    registry=registry,
                    worker_id="w0",
                    batch_size=100,
                    heartbeat_interval_seconds=0.2,
                    stale_claim_threshold_seconds=600,
                ).execute(ids.run, ids.token)
        except BaseException as exc:  # reported through the assertions below
            outcome["error"] = exc

    # A daemon, so a run that never comes back can't keep the test process from ending.
    worker = threading.Thread(target=execute, daemon=True)
    try:
        worker.start()
        # The run's own session, waiting on the table's lock.
        _until(lambda: [pid for pid, waiting in _sessions(pg_config, ours) if waiting == "Lock"])
    except BaseException:
        # The tests' own cleanup starts only once this returns: without this the lock stayed
        # held and the run blocked, and the next test's reset of the database waited on both.
        _let_the_run_end(blocker, worker)
        raise
    return ids, blocker, ours, worker, outcome


def _let_the_run_end(blocker, worker):
    try:
        blocker.rollback()
    finally:
        blocker.close()
        if worker.is_alive():
            worker.join(30)


def _room(control_plane, pipeline_id):
    with Session(control_plane) as s:
        return run_limits.has_room(s, pipeline_id)


def _row(control_plane, run_id):
    with Session(control_plane) as s:
        run = s.get(PipelineRun, run_id)
        return run.status, run.releasing_until, run.releasing_token


def _cancel(control_plane, ids):
    with Session(control_plane) as s:
        cancel_run(s, ids.tenant, ids.run, SimpleNamespace(label="ops@x.com"))


def _watch_the_release(mocker, pg_config, ours):
    # How many of the run's sessions the server still had at the moment the place was given up.
    left: list[int] = []
    real = executor_module.let_go

    def let_go(session, run_id, token):
        left.append(len(_sessions(pg_config, ours)))
        return real(session, run_id, token)

    mocker.patch.object(executor_module, "let_go", let_go)
    return left


def test_a_canceled_run_holds_its_place_for_as_long_as_its_call_cannot_be_stopped(pg_config, control_plane, mocker):
    # A call a cancel doesn't reach, as a CDC drain's is: here by making the source's cancel do
    # nothing. The worker is asked to stop and can't yet; its session is still on the server.
    mocker.patch("ferryman.worker.executor.log")
    mocker.patch("ferryman.worker.heartbeat.log")
    mocker.patch.object(PostgresSource, "cancel", lambda self: None)
    ids, blocker, ours, worker, outcome = _blocked_run(pg_config, control_plane)
    left = _watch_the_release(mocker, pg_config, ours)
    try:
        assert _room(control_plane, ids.waiting_pipeline) is False

        _cancel(control_plane, ids)
        # Several heartbeats later, each of which found the claim gone and asked the call to stop.
        time.sleep(1.5)

        assert worker.is_alive(), outcome
        status, until, token = _row(control_plane, ids.run)
        assert (status, token) == (RunStatus.CANCELED, ids.token)
        assert until is not None
        assert [w for _, w in _sessions(pg_config, ours)].count("Lock") == 1, "the run's session is gone"
        assert _room(control_plane, ids.waiting_pipeline) is False, "the place was given up under an open session"
        assert left == []
    finally:
        _let_the_run_end(blocker, worker)

    assert not worker.is_alive()
    assert "error" not in outcome, outcome.get("error")
    assert left == [0], "the place was given up while the run still had sessions on the server"
    assert _row(control_plane, ids.run) == (RunStatus.CANCELED, None, None)
    assert _sessions(pg_config) == []
    assert _room(control_plane, ids.waiting_pipeline) is True


def test_a_canceled_runs_blocked_query_is_stopped_and_its_place_given_up_after_its_sessions_close(
    pg_config, control_plane, mocker
):
    # The real cancel: the heartbeat finds the claim gone and cancels the query on the server,
    # while the lock it waited for is still held.
    mocker.patch("ferryman.worker.executor.log")
    mocker.patch("ferryman.worker.heartbeat.log")
    ids, blocker, ours, worker, outcome = _blocked_run(pg_config, control_plane)
    left = _watch_the_release(mocker, pg_config, ours)
    try:
        _cancel(control_plane, ids)
        worker.join(20)

        assert not worker.is_alive(), "the blocked query was never stopped"
        assert "error" not in outcome, outcome.get("error")
        assert left == [0], "the place was given up while the run still had sessions on the server"
        assert _row(control_plane, ids.run) == (RunStatus.CANCELED, None, None)
        assert _sessions(pg_config, ours) == []
        assert _room(control_plane, ids.waiting_pipeline) is True
    finally:
        _let_the_run_end(blocker, worker)
