import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from ferryman.db.base import Base
from ferryman.db.models.connection import Connection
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
from ferryman.worker.heartbeat import ClaimHeartbeat

_STALE = datetime.now(timezone.utc) - timedelta(seconds=700)


@pytest.fixture
def file_engine(tmp_path):
    # The heartbeat runs on its own thread and connection; in-memory SQLite gives each
    # connection a separate empty database, so these tests need a file.
    engine = create_engine(f"sqlite:///{tmp_path / 'hb.db'}")
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


def _claimed_run(engine, token):
    with Session(engine) as s:
        t = Tenant(id=uuid.uuid4(), name="t")
        sc = Connection(is_source=True, id=uuid.uuid4(), tenant_id=t.id, name="s", connector="fake", config={})
        dc = Connection(is_destination=True, id=uuid.uuid4(), tenant_id=t.id, name="d", connector="fake", config={})
        p = Pipeline(
            id=uuid.uuid4(),
            tenant_id=t.id,
            name="p",
            source_config_id=sc.id,
            destination_config_id=dc.id,
            stream="users",
            read_strategy=ReadStrategy.FULL_LOAD,
            primary_key_columns=["id"],
            write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE,
            schedule_type=ScheduleType.MANUAL,
            status=PipelineStatus.ACTIVE,
        )
        run = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=t.id,
            pipeline_id=p.id,
            status=RunStatus.RUNNING,
            worker_id="w",
            claim_token=token,
            queued_at=datetime.now(timezone.utc),
        )
        # In FK order: with no relationship() declared, add_all doesn't order the inserts.
        for row in (t, sc, dc, p, run):
            s.add(row)
            s.flush()
        s.add(RunClaim(run_id=run.id, worker_id="w", claimed_at=_STALE))
        s.commit()
        return run.id


def _claimed_at(engine, run_id):
    with Session(engine) as s:
        value = s.scalar(sa.select(RunClaim.claimed_at).where(RunClaim.run_id == run_id))
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def test_beat_refreshes_the_claim(file_engine):
    token = uuid.uuid4()
    run_id = _claimed_run(file_engine, token)
    hb = ClaimHeartbeat(file_engine, run_id, token, interval_seconds=60)
    hb.beat()
    assert _claimed_at(file_engine, run_id) > _STALE
    assert not hb.lost


def test_beat_reports_a_claim_taken_over_by_another_worker(file_engine):
    run_id = _claimed_run(file_engine, uuid.uuid4())
    hb = ClaimHeartbeat(file_engine, run_id, uuid.uuid4(), interval_seconds=60)
    hb.beat()
    assert hb.lost
    assert _claimed_at(file_engine, run_id) == _STALE


def test_beat_reports_a_deleted_claim(file_engine):
    token = uuid.uuid4()
    run_id = _claimed_run(file_engine, token)
    with Session(file_engine) as s:
        s.execute(sa.delete(RunClaim))
        s.commit()
    hb = ClaimHeartbeat(file_engine, run_id, token, interval_seconds=60)
    hb.beat()
    assert hb.lost


def test_thread_beats_on_the_interval_until_stopped(file_engine):
    token = uuid.uuid4()
    run_id = _claimed_run(file_engine, token)
    hb = ClaimHeartbeat(file_engine, run_id, token, interval_seconds=0.05)
    hb.start()
    time.sleep(0.3)
    hb.stop()
    first = _claimed_at(file_engine, run_id)
    assert first > _STALE
    time.sleep(0.15)
    assert _claimed_at(file_engine, run_id) == first, "no beats after stop()"


def test_thread_survives_a_failed_beat(file_engine, monkeypatch):
    token = uuid.uuid4()
    run_id = _claimed_run(file_engine, token)
    hb = ClaimHeartbeat(file_engine, run_id, token, interval_seconds=0.05)
    real_beat, calls = hb.beat, []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise sa.exc.OperationalError("UPDATE", {}, Exception("connection reset"))
        real_beat()

    monkeypatch.setattr(hb, "beat", flaky)
    hb.start()
    time.sleep(0.3)
    hb.stop()
    assert len(calls) > 1
    assert _claimed_at(file_engine, run_id) > _STALE


def test_stop_returns_even_if_a_beat_never_finishes(file_engine, monkeypatch, mocker):
    # stop() joined with no timeout, so a beat blocked on a hung control-plane connection
    # kept the executor in its finally block: no terminal status, no SIGTERM handling.
    log = mocker.patch("ferryman.worker.heartbeat.log")
    token = uuid.uuid4()
    run_id = _claimed_run(file_engine, token)
    hb = ClaimHeartbeat(file_engine, run_id, token, interval_seconds=0.02)
    release = threading.Event()
    monkeypatch.setattr(hb, "beat", lambda: release.wait())
    monkeypatch.setattr("ferryman.worker.heartbeat._STOP_TIMEOUT_SECONDS", 0.3)
    threading.Timer(3, release.set).start()  # a regression must fail, not hang the suite
    hb.start()
    time.sleep(0.1)
    started = time.monotonic()
    hb.stop()
    elapsed = time.monotonic() - started
    release.set()
    assert elapsed < 2
    log.warning.assert_called()


def test_the_thread_reports_each_beat_even_one_that_failed(file_engine, monkeypatch, mocker):
    # The liveness probe hears from this thread while the worker's loop is blocked in a run.
    # A failed beat still counts: a database outage must not restart a worker that is fine.
    token = uuid.uuid4()
    run_id = _claimed_run(file_engine, token)
    reported = []
    hb = ClaimHeartbeat(file_engine, run_id, token, interval_seconds=0.05, on_beat=lambda: reported.append(1))

    def failing():
        raise sa.exc.OperationalError("UPDATE", {}, Exception("connection reset"))

    monkeypatch.setattr(hb, "beat", failing)
    mocker.patch("ferryman.worker.heartbeat.log")
    from prometheus_client import REGISTRY

    failures = REGISTRY.get_sample_value("ferryman_heartbeat_failures_total") or 0
    hb.start()
    time.sleep(0.3)
    hb.stop()
    assert len(reported) >= 2
    assert REGISTRY.get_sample_value("ferryman_heartbeat_failures_total") - failures == len(reported)


def test_the_thread_logs_with_the_ids_bound_where_it_was_created(file_engine):
    from ferryman.logs import _context, log_context

    token = uuid.uuid4()
    run_id = _claimed_run(file_engine, token)
    seen = []
    with log_context(run_id=run_id, worker_id="w-1"):
        hb = ClaimHeartbeat(
            file_engine, run_id, token, interval_seconds=0.02, on_beat=lambda: seen.append(_context.get())
        )
    hb.start()
    time.sleep(0.1)
    hb.stop()
    assert seen and seen[0] == {"run_id": str(run_id), "worker_id": "w-1"}


def _run_row(engine, run_id):
    with Session(engine) as s:
        run = s.get(PipelineRun, run_id)
        claim = s.get(RunClaim, run_id)
        return run.status, run.error_message, run.claim_token, claim


def test_expire_fails_the_run_and_revokes_its_claim(file_engine):
    token = uuid.uuid4()
    run_id = _claimed_run(file_engine, token)
    hb = ClaimHeartbeat(file_engine, run_id, token, interval_seconds=60, timeout_message="too long")
    assert hb.expire() is True
    status, message, claim_token, claim = _run_row(file_engine, run_id)
    assert (status, message, claim_token, claim) == (RunStatus.FAILED, "too long", None, None)


def _releasing_until(engine, run_id):
    with Session(engine) as s:
        until = s.get(PipelineRun, run_id).releasing_until
    return until if until is None or until.tzinfo else until.replace(tzinfo=timezone.utc)


def test_expire_keeps_the_runs_place_for_as_long_as_it_is_told(file_engine):
    # The run's thread may be blocked in a call that outlives this: until it has let go, the run
    # still counts against its connections' limits (#478).
    token = uuid.uuid4()
    run_id = _claimed_run(file_engine, token)
    hb = ClaimHeartbeat(file_engine, run_id, token, interval_seconds=60, release_hold_seconds=600)
    before = datetime.now(timezone.utc)

    assert hb.expire() is True

    until = _releasing_until(file_engine, run_id)
    assert before + timedelta(seconds=600) <= until <= datetime.now(timezone.utc) + timedelta(seconds=600)


def test_expire_records_whose_hold_it_is(file_engine):
    token = uuid.uuid4()
    run_id = _claimed_run(file_engine, token)

    assert ClaimHeartbeat(file_engine, run_id, token, interval_seconds=60, release_hold_seconds=600).expire()

    with Session(file_engine) as s:
        assert s.get(PipelineRun, run_id).releasing_token == token


def test_expire_holds_no_place_when_told_no_time(file_engine):
    token = uuid.uuid4()
    run_id = _claimed_run(file_engine, token)

    assert ClaimHeartbeat(file_engine, run_id, token, interval_seconds=60).expire() is True

    assert _releasing_until(file_engine, run_id) is None


def test_expire_stamps_nothing_on_a_run_it_does_not_own(file_engine):
    run_id = _claimed_run(file_engine, uuid.uuid4())
    hb = ClaimHeartbeat(file_engine, run_id, uuid.uuid4(), interval_seconds=60, release_hold_seconds=600)

    assert hb.expire() is False

    assert _releasing_until(file_engine, run_id) is None


def test_expire_out_of_retries_raises_the_alert_in_the_same_commit(file_engine):
    from ferryman.db.models.alert import AlertDelivery

    token = uuid.uuid4()
    run_id = _claimed_run(file_engine, token)
    with Session(file_engine) as s:
        s.execute(sa.update(Pipeline).values(max_retries=0))
        s.commit()
    hb = ClaimHeartbeat(file_engine, run_id, token, interval_seconds=60, timeout_message="too long")
    assert hb.expire() is True
    with Session(file_engine) as s:
        assert s.scalar(sa.select(Pipeline.alert_failure_at)) is not None
        # No channel: the incident is opened all the same, and nothing is queued.
        assert s.scalars(sa.select(AlertDelivery)).all() == []


def test_expire_leaves_a_run_that_another_worker_owns(file_engine):
    run_id = _claimed_run(file_engine, uuid.uuid4())
    hb = ClaimHeartbeat(file_engine, run_id, uuid.uuid4(), interval_seconds=60, timeout_message="x")
    assert hb.expire() is False
    status, _, claim_token, claim = _run_row(file_engine, run_id)
    assert status == RunStatus.RUNNING and claim_token is not None and claim is not None


def test_expire_leaves_a_run_that_already_finished(file_engine):
    token = uuid.uuid4()
    run_id = _claimed_run(file_engine, token)
    with Session(file_engine) as s:
        s.execute(sa.update(PipelineRun).values(status=RunStatus.SUCCEEDED))
        s.commit()
    hb = ClaimHeartbeat(file_engine, run_id, token, interval_seconds=60, timeout_message="x")
    assert hb.expire() is False
    assert _run_row(file_engine, run_id)[0] == RunStatus.SUCCEEDED


def test_a_lost_claim_cancels_the_runs_calls_once_and_the_thread_stops(file_engine, mocker):
    mocker.patch("ferryman.worker.heartbeat.log")
    run_id = _claimed_run(file_engine, uuid.uuid4())
    canceled = []
    # Another token: the run was canceled or reclaimed.
    hb = ClaimHeartbeat(
        file_engine,
        run_id,
        uuid.uuid4(),
        interval_seconds=0.02,
        on_lost=lambda: canceled.append(1),
    )
    hb.start()
    time.sleep(0.3)
    hb.stop()
    assert hb.lost and not hb.timed_out
    assert canceled == [1]


def test_past_its_deadline_the_thread_stops_the_run_cancels_once_and_goes_quiet(file_engine, mocker):
    mocker.patch("ferryman.worker.heartbeat.log")
    token = uuid.uuid4()
    run_id = _claimed_run(file_engine, token)
    canceled, beats = [], []
    hb = ClaimHeartbeat(
        file_engine,
        run_id,
        token,
        interval_seconds=0.02,
        on_beat=lambda: beats.append(1),
        deadline=time.monotonic() + 0.1,
        timeout_message="too long",
        on_timeout=lambda: canceled.append(1),
    )
    hb.start()
    time.sleep(0.4)
    beats_after = len(beats)
    time.sleep(0.2)
    hb.stop()
    assert hb.timed_out and hb.lost
    assert canceled == [1]
    # Silent once stopped: a worker whose stuck call could not be canceled must stop looking
    # live, so the orchestrator restarts it.
    assert len(beats) == beats_after
    assert _run_row(file_engine, run_id)[0] == RunStatus.FAILED


def test_a_run_finished_before_its_deadline_is_not_canceled(file_engine, mocker):
    mocker.patch("ferryman.worker.heartbeat.log")
    token = uuid.uuid4()
    run_id = _claimed_run(file_engine, token)
    with Session(file_engine) as s:
        s.execute(sa.update(PipelineRun).values(status=RunStatus.SUCCEEDED))
        s.commit()
    canceled = []
    hb = ClaimHeartbeat(
        file_engine,
        run_id,
        token,
        interval_seconds=0.02,
        deadline=time.monotonic(),
        timeout_message="x",
        on_timeout=lambda: canceled.append(1),
    )
    hb.start()
    time.sleep(0.2)
    hb.stop()
    assert not hb.timed_out
    assert canceled == []
