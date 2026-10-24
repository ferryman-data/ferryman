import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from dataroute.db.base import Base
from dataroute.db.models.destination_config import DestinationConfig
from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.run_claim import RunClaim
from dataroute.db.models.source_config import SourceConfig
from dataroute.db.models.tenant import Tenant
from dataroute.enums import (
    DeleteStrategy, PipelineStatus, ReadStrategy, RunStatus, ScheduleType, WriteMode,
)
from dataroute.worker.heartbeat import ClaimHeartbeat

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
        sc = SourceConfig(id=uuid.uuid4(), tenant_id=t.id, name="s", connector="fake", config={})
        dc = DestinationConfig(id=uuid.uuid4(), tenant_id=t.id, name="d", connector="fake", config={})
        p = Pipeline(
            id=uuid.uuid4(), tenant_id=t.id, name="p", source_config_id=sc.id,
            destination_config_id=dc.id, stream="users", read_strategy=ReadStrategy.FULL_LOAD,
            primary_key_columns=["id"], write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE, schedule_type=ScheduleType.MANUAL,
            status=PipelineStatus.ACTIVE,
        )
        run = PipelineRun(
            id=uuid.uuid4(), tenant_id=t.id, pipeline_id=p.id, status=RunStatus.RUNNING,
            worker_id="w", claim_token=token, queued_at=datetime.now(timezone.utc),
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
    log = mocker.patch("dataroute.worker.heartbeat.log")
    token = uuid.uuid4()
    run_id = _claimed_run(file_engine, token)
    hb = ClaimHeartbeat(file_engine, run_id, token, interval_seconds=0.02)
    release = threading.Event()
    monkeypatch.setattr(hb, "beat", lambda: release.wait())
    monkeypatch.setattr("dataroute.worker.heartbeat._STOP_TIMEOUT_SECONDS", 0.3)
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
    hb = ClaimHeartbeat(
        file_engine, run_id, token, interval_seconds=0.05, on_beat=lambda: reported.append(1)
    )

    def failing():
        raise sa.exc.OperationalError("UPDATE", {}, Exception("connection reset"))

    monkeypatch.setattr(hb, "beat", failing)
    mocker.patch("dataroute.worker.heartbeat.log")
    from prometheus_client import REGISTRY

    failures = REGISTRY.get_sample_value("dataroute_heartbeat_failures_total") or 0
    hb.start()
    time.sleep(0.3)
    hb.stop()
    assert len(reported) >= 2
    assert REGISTRY.get_sample_value("dataroute_heartbeat_failures_total") - failures == len(reported)


def test_the_thread_logs_with_the_ids_bound_where_it_was_created(file_engine):
    from dataroute.logs import _context, log_context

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
