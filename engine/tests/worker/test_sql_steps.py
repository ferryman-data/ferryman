import threading
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
import sqlalchemy as sa
from prometheus_client import REGISTRY
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from ferryman.db.base import Base
from ferryman.db.models.connection import Connection
from ferryman.db.models.job import Job, JobRun, SqlStepRun
from ferryman.db.models.tenant import Tenant
from ferryman.enums import ConnectionStatus, JobRunStatus, ParameterType, RunStatus, ScheduleType
from ferryman.errors import PipelineConfigError
from ferryman.parameters import Value
from ferryman.worker.service import BatchWorker
from ferryman.worker.signals import ShutdownFlag
from ferryman.worker.sql_steps import SqlStepExecutor, SqlStepHeartbeat, claim_next

SQL = "INSERT INTO report SELECT * FROM orders"


def _destination(runs_sql=True) -> MagicMock:
    dst = MagicMock()
    dst.runs_sql = runs_sql
    dst.display_name = "Fake"
    dst.config_schema = {}
    dst.cloud_replaces = ()
    dst.run_sql.return_value = 7
    return dst


def _registry(destination) -> MagicMock:
    registry = MagicMock()
    registry.destination_type.return_value = registry.get_destination.return_value = destination
    return registry


def _queued(session, tenant, dest_config, statement=SQL, scheduled_for=None, attempt=1) -> SqlStepRun:
    job = Job(tenant_id=tenant.id, name=f"job-{uuid.uuid4().hex[:6]}", schedule_type=ScheduleType.MANUAL)
    session.add(job)
    session.flush()
    step = {"kind": "SQL", "name": "report", "connection_id": str(dest_config.id), "statement": statement}
    job_run = JobRun(tenant_id=tenant.id, job_id=job.id, status=JobRunStatus.RUNNING, steps=[step], position=0)
    session.add(job_run)
    session.flush()
    run = SqlStepRun(
        tenant_id=tenant.id,
        job_run_id=job_run.id,
        position=0,
        attempt=attempt,
        connection_id=dest_config.id,
        status=RunStatus.QUEUED,
        scheduled_for=scheduled_for,
    )
    session.add(run)
    session.commit()
    return run


def _run_claimed(session, destination, **options) -> None:
    run_id, token = claim_next(session, "w1")
    with patch("ferryman.worker.sql_steps.resolve_connection", return_value={"host": "h"}):
        SqlStepExecutor(session, _registry(destination), **options).execute(run_id, token)


def _finished(outcome: str) -> float:
    return REGISTRY.get_sample_value("ferryman_sql_steps_finished_total", {"outcome": outcome}) or 0


def test_a_claim_takes_the_oldest_due_step_under_a_fresh_token(session, tenant, dest_config):
    waiting = _queued(session, tenant, dest_config, scheduled_for=datetime.now(timezone.utc) + timedelta(hours=1))
    due = _queued(session, tenant, dest_config)

    process_id = uuid.uuid4()

    run_id, token = claim_next(session, "w1", process_id)

    session.refresh(due)
    assert run_id == due.id
    assert (due.status, due.claim_token, due.worker_id) == (RunStatus.RUNNING, token, "w1")
    # The claiming worker's own row, which tells it from another started under the same name.
    assert due.process_id == process_id
    assert due.heartbeat_at is not None and due.started_at is not None
    # The retry still waiting out its backoff is nobody's yet.
    assert claim_next(session, "w2") is None
    session.refresh(waiting)
    assert waiting.status == RunStatus.QUEUED


@pytest.mark.parametrize("status", [ConnectionStatus.PAUSED, ConnectionStatus.DISABLED])
def test_a_step_is_not_claimed_while_its_connection_is_held(session, tenant, dest_config, status):
    _queued(session, tenant, dest_config)
    dest_config.status = status
    session.commit()
    assert claim_next(session, "w1") is None

    dest_config.status = ConnectionStatus.ACTIVE
    session.commit()
    assert claim_next(session, "w1") is not None


def test_a_step_runs_its_sql_on_its_connection_and_records_the_rows(session, tenant, dest_config):
    run = _queued(session, tenant, dest_config)
    destination = _destination()
    before = _finished("succeeded")

    _run_claimed(session, destination)

    session.refresh(run)
    assert (run.status, run.rows_affected, run.claim_token) == (RunStatus.SUCCEEDED, 7, None)
    assert run.completed_at is not None and run.error_message is None
    destination.connect.assert_called_once_with({"host": "h"})
    destination.run_sql.assert_called_once_with(SQL, {})
    destination.close.assert_called_once()
    assert _finished("succeeded") - before == 1


def _with_parameters(session, run, statement, *, parameters=None, outputs=None, before=()) -> JobRun:
    # The queued step's job run, given steps before it and the values it was queued with.
    job_run = session.get(JobRun, run.job_run_id)
    step = {**job_run.steps[0], "statement": statement}
    job_run.steps = [*before, step]
    job_run.position = run.position = len(before)
    job_run.parameters = parameters
    job_run.outputs = outputs
    job_run.scheduled_for = datetime(2026, 11, 30, 6, 0, tzinfo=timezone.utc)
    session.commit()
    return job_run


def test_a_step_is_sent_with_the_values_its_text_names_and_keeps_them(session, tenant, dest_config):
    statement = (
        "DELETE FROM report WHERE day = {{ params.day }}; "
        'INSERT INTO audit VALUES ({{ run.id }}, {{ run.scheduled_for }}, {{ steps["orders"].rows_written }}, '
        '{{ steps["orders"].watermark_after }}, {{ steps["orders"].rows_deleted }})'
    )
    run = _queued(session, tenant, dest_config)
    job_run = _with_parameters(
        session,
        run,
        statement,
        parameters={"day": {"type": "DATE", "value": "2026-11-30"}},
        outputs={"0": {"rows_written": 12, "watermark_after": 1700, "rows_deleted": None}},
        before=[{"kind": "PIPELINE", "pipeline_id": str(uuid.uuid4()), "pipeline_name": "orders"}],
    )
    destination = _destination()

    _run_claimed(session, destination)

    expected = {
        "params.day": Value(ParameterType.DATE, "2026-11-30"),
        "run.id": Value(ParameterType.TEXT, str(job_run.id)),
        "run.scheduled_for": Value(ParameterType.TIMESTAMP, "2026-11-30T06:00:00+00:00"),
        'steps["orders"].rows_written': Value(ParameterType.INTEGER, "12"),
        # A watermark is its checkpoint's value as text, whatever it is; a count nobody knows is NULL.
        'steps["orders"].watermark_after': Value(ParameterType.TEXT, "1700"),
        'steps["orders"].rows_deleted': Value(ParameterType.INTEGER, None),
    }
    destination.run_sql.assert_called_once_with(statement, expected)
    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED
    assert run.parameters == {key: value.stored() for key, value in expected.items()}


@pytest.mark.parametrize(
    ("statement", "said"),
    [
        ("SELECT {{ params.missing }}", "no parameter named missing"),
        ('SELECT {{ steps["orders"].rows_written }}', "did not run in this job run"),
        ('SELECT {{ steps["nobody"].rows_written }}', 'no step named "nobody"'),
        ("SELECT {{ run.nothing }}", "no value named nothing"),
        ("SELECT {{ params.day.more }}", "is not a parameter"),
    ],
)
def test_a_step_naming_a_value_it_has_none_for_sends_nothing(session, tenant, dest_config, statement, said):
    run = _queued(session, tenant, dest_config)
    _with_parameters(
        session,
        run,
        statement,
        parameters={"day": {"type": "DATE", "value": None}},
        before=[{"kind": "PIPELINE", "pipeline_id": str(uuid.uuid4()), "pipeline_name": "orders"}],
    )
    destination = _destination()

    _run_claimed(session, destination)

    session.refresh(run)
    assert run.status == RunStatus.CONFIG_ERROR
    assert said in run.error_message
    destination.connect.assert_not_called()
    destination.run_sql.assert_not_called()


def test_an_error_a_retry_would_repeat_is_a_configuration_error_with_the_databases_words(session, tenant, dest_config):
    run = _queued(session, tenant, dest_config)
    destination = _destination()
    destination.run_sql.side_effect = PipelineConfigError('relation "orders" does not exist (SQLSTATE 42P01)')

    _run_claimed(session, destination)

    session.refresh(run)
    assert run.status == RunStatus.CONFIG_ERROR
    assert run.error_message == 'relation "orders" does not exist (SQLSTATE 42P01)'
    destination.close.assert_called_once()


def test_any_other_error_is_a_failure(session, tenant, dest_config):
    run = _queued(session, tenant, dest_config)
    destination = _destination()
    destination.connect.side_effect = ConnectionError("no route to host")

    with patch("ferryman.worker.sql_steps.log"):
        _run_claimed(session, destination)

    session.refresh(run)
    assert (run.status, run.error_message) == (RunStatus.FAILED, "ConnectionError: no route to host")
    destination.run_sql.assert_not_called()


def test_an_error_holding_a_nul_is_recorded_without_it(session, tenant, dest_config):
    run = _queued(session, tenant, dest_config)
    destination = _destination()
    destination.run_sql.side_effect = RuntimeError("bad \x00 byte")

    with patch("ferryman.worker.sql_steps.log"):
        _run_claimed(session, destination)

    session.refresh(run)
    assert (run.status, run.error_message) == (RunStatus.FAILED, "RuntimeError: bad \ufffd byte")


def test_a_destination_with_no_engine_is_refused_before_it_connects(session, tenant, dest_config):
    run = _queued(session, tenant, dest_config)
    destination = _destination(runs_sql=False)

    _run_claimed(session, destination)

    session.refresh(run)
    assert (run.status, run.error_message) == (RunStatus.CONFIG_ERROR, "Fake can't run SQL")
    destination.connect.assert_not_called()


def test_a_step_whose_connection_is_gone_or_no_longer_a_destination_is_a_configuration_error(
    session, tenant, dest_config, source_config
):
    gone = _queued(session, tenant, dest_config)
    gone.connection_id = uuid.uuid4()
    session.commit()
    _run_claimed(session, _destination())
    session.refresh(gone)
    assert (gone.status, gone.error_message) == (RunStatus.CONFIG_ERROR, "The step's connection no longer exists")

    source_only = _queued(session, tenant, source_config)
    _run_claimed(session, _destination())
    session.refresh(source_only)
    assert source_only.error_message == "Connection 'Test Source' is no longer a destination"


def test_a_step_canceled_before_its_worker_reads_it_opens_nothing(session, tenant, dest_config):
    run = _queued(session, tenant, dest_config)
    run_id, token = claim_next(session, "w1")
    run.status = RunStatus.CANCELED
    run.claim_token = None
    session.commit()
    destination = _destination()

    SqlStepExecutor(session, _registry(destination)).execute(run_id, token)

    session.refresh(run)
    assert run.status == RunStatus.CANCELED
    destination.connect.assert_not_called()


def test_a_step_canceled_while_its_sql_runs_is_left_as_canceled(session, tenant, dest_config):
    run = _queued(session, tenant, dest_config)
    destination = _destination()

    def canceled_meanwhile(_sql, _values):
        with Session(session.get_bind()) as other:
            other.execute(sa.update(SqlStepRun).values(status=RunStatus.CANCELED, claim_token=None))
            other.commit()
        return 3

    destination.run_sql.side_effect = canceled_meanwhile
    before = _finished("claim_lost")

    _run_claimed(session, destination)

    session.refresh(run)
    assert (run.status, run.rows_affected) == (RunStatus.CANCELED, None)
    assert _finished("claim_lost") - before == 1


def test_a_worker_that_is_stopping_hands_the_step_back_unspent(session, tenant, dest_config):
    run = _queued(session, tenant, dest_config)
    destination = _destination()
    stopping = ShutdownFlag()
    stopping.set()

    _run_claimed(session, destination, shutdown=stopping)

    session.refresh(run)
    assert (run.status, run.claim_token, run.attempt, run.started_at) == (RunStatus.QUEUED, None, 1, None)
    destination.connect.assert_not_called()


@pytest.fixture
def file_engine(tmp_path):
    # The heartbeat beats on a connection of its own: in-memory SQLite would give it an empty database.
    engine = create_engine(f"sqlite:///{tmp_path / 'cp.db'}")
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


def _seeded(file_engine):
    session = Session(file_engine)
    tenant = Tenant(id=uuid.uuid4(), name="t")
    session.add(tenant)
    session.flush()
    dest = Connection(is_destination=True, tenant_id=tenant.id, name="d", connector="fake", config={})
    session.add(dest)
    session.commit()
    return session, tenant, dest


def test_the_heartbeat_keeps_the_step_alive_and_notices_a_cancel(file_engine):
    session, tenant, dest = _seeded(file_engine)
    with session:
        run = _queued(session, tenant, dest)
        run_id, token = claim_next(session, "w1")
        first = session.get(SqlStepRun, run_id).heartbeat_at
        beat = SqlStepHeartbeat(file_engine, run_id, token, interval_seconds=60)

        beat.beat()
        session.expire_all()
        assert session.get(SqlStepRun, run_id).heartbeat_at >= first
        assert not beat.lost

        run.status = RunStatus.CANCELED
        run.claim_token = None
        session.commit()
        beat.beat()
        assert beat.lost


def test_a_step_past_its_time_limit_is_failed_and_its_statement_canceled(file_engine):
    session, tenant, dest = _seeded(file_engine)
    with session:
        run = _queued(session, tenant, dest)
        destination = _destination()
        released = threading.Event()
        destination.cancel.side_effect = released.set

        def blocked(_sql, _values):
            assert released.wait(10), "the statement was never canceled"
            raise RuntimeError("canceling statement due to user request")

        destination.run_sql.side_effect = blocked
        before = _finished("timed_out")

        _run_claimed(session, destination, heartbeat_interval_seconds=0.05, run_timeout_seconds=0.1)

        session.refresh(run)
        assert run.status == RunStatus.FAILED and run.claim_token is None
        assert run.error_message == "The step exceeded its time limit of 0s and was stopped."
        assert _finished("timed_out") - before == 1


def test_the_worker_takes_sql_steps_between_pipeline_runs(session, tenant, dest_config):
    run = _queued(session, tenant, dest_config)
    pipeline_runs = MagicMock()
    sql = MagicMock()
    worker = BatchWorker(session, pipeline_runs, "w1", 0, ShutdownFlag(), sql_executor=sql)

    worker.run_once()

    session.refresh(run)
    sql.execute.assert_called_once_with(run.id, run.claim_token)
    pipeline_runs.execute.assert_not_called()
    worker.run_once()
    assert sql.execute.call_count == 1


def test_a_step_ended_while_it_was_connecting_sends_no_sql(file_engine):
    session, tenant, dest = _seeded(file_engine)
    with session:
        run = _queued(session, tenant, dest)
        destination = _destination()
        canceled = threading.Event()
        destination.cancel.side_effect = canceled.set

        def connecting(_config):
            with Session(file_engine) as other:
                other.execute(sa.update(SqlStepRun).values(status=RunStatus.CANCELED, claim_token=None))
                other.commit()
            assert canceled.wait(10), "the heartbeat never noticed the cancel"

        destination.connect.side_effect = connecting
        before = _finished("claim_lost")

        _run_claimed(session, destination, heartbeat_interval_seconds=0.05)

        destination.run_sql.assert_not_called()
        session.refresh(run)
        assert run.status == RunStatus.CANCELED
        assert _finished("claim_lost") - before == 1
