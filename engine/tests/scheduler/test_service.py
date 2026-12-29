import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
import sqlalchemy as sa

from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.enums import (
    DeleteStrategy,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    WriteMode,
)
from ferryman.scheduler.service import SchedulerService


def _make_pipeline(session, tenant, schedule_type=ScheduleType.SLA_DRIVEN, name="sched-test"):
    sc = Connection(is_source=True, id=uuid.uuid4(), tenant_id=tenant.id, name=f"s-{name}", connector="f", config={})
    dc = Connection(
        is_destination=True, id=uuid.uuid4(), tenant_id=tenant.id, name=f"d-{name}", connector="f", config={}
    )
    session.add_all([sc, dc])
    session.flush()
    p = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=name,
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="tbl",
        read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=schedule_type,
        schedule_config={"sla_seconds": 3600, "min_interval_seconds": 60}
        if schedule_type == ScheduleType.SLA_DRIVEN
        else {"interval_seconds": 3600}
        if schedule_type == ScheduleType.FIXED_INTERVAL
        else None,
        status=PipelineStatus.ACTIVE,
    )
    session.add(p)
    session.commit()
    return p


class _OneShotFlag:
    # is_set() returns False on the first call, True afterwards: one loop iteration.
    def __init__(self) -> None:
        self._calls = 0

    def is_set(self) -> bool:
        self._calls += 1
        return self._calls > 1

    def set(self) -> None:
        pass


def test_each_tick_marks_progress_even_when_it_fails(session):
    # Liveness hears from this loop. A failed tick (the database is down) still counts:
    # restarting the scheduler would not bring the database back.
    from ferryman.ops import Progress

    progress = MagicMock(spec=Progress)
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    with (
        patch.object(svc, "tick", side_effect=RuntimeError("database is down")),
        patch("ferryman.scheduler.service.log"),
    ):
        svc.run(interval_seconds=0, shutdown=_OneShotFlag(), progress=progress)
    progress.beat.assert_called_once()


def test_its_state_says_when_it_last_ticked_and_how_many_ticks_failed(session):
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    assert svc.state() == {"last_tick_ago_seconds": None, "tick_seconds": None, "tick_errors": 0}

    svc.run(interval_seconds=0, shutdown=_OneShotFlag())
    ticked = svc.state()
    with (
        patch.object(svc, "tick", side_effect=RuntimeError("database is down")),
        patch("ferryman.scheduler.service.log"),
    ):
        svc.run(interval_seconds=0, shutdown=_OneShotFlag())

    assert 0 <= ticked["last_tick_ago_seconds"] < 5
    assert ticked["tick_seconds"] >= 0 and ticked["tick_errors"] == 0
    after = svc.state()
    assert (after["tick_seconds"], after["tick_errors"]) == (ticked["tick_seconds"], 1)
    assert after["last_tick_ago_seconds"] >= ticked["last_tick_ago_seconds"]


def test_it_removes_a_process_silent_for_a_day_and_only_hourly(session):
    from ferryman.db.models.process import Process
    from ferryman.enums import ProcessRole

    def gone():
        session.add(
            Process(
                role=ProcessRole.WORKER,
                name="gone",
                version="0",
                last_seen_at=datetime.now(timezone.utc) - timedelta(days=2),
                state={},
            )
        )
        session.commit()

    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    gone()
    svc.purge_processes(now=1000.0)
    assert session.scalar(sa.select(sa.func.count()).select_from(Process)) == 0

    gone()
    svc.purge_processes(now=1000.0 + 3599)
    assert session.scalar(sa.select(sa.func.count()).select_from(Process)) == 1
    svc.purge_processes(now=1000.0 + 3600)
    assert session.scalar(sa.select(sa.func.count()).select_from(Process)) == 0


def test_scheduler_run_loop_ticks_once(session, tenant):
    pipeline = _make_pipeline(session, tenant, name="run-loop")
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)

    svc.run(interval_seconds=0, shutdown=_OneShotFlag())

    count = session.scalar(
        sa.select(sa.func.count()).select_from(PipelineRun).where(PipelineRun.pipeline_id == pipeline.id)
    )
    assert count == 1


def test_scheduler_queues_run_for_active_pipeline(session, tenant):
    pipeline = _make_pipeline(session, tenant)
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    svc.tick()

    run = session.scalar(sa.select(PipelineRun).where(PipelineRun.pipeline_id == pipeline.id))
    assert run is not None
    assert run.status == RunStatus.QUEUED


def test_scheduler_does_not_double_queue(session, tenant):
    pipeline = _make_pipeline(session, tenant, name="no-double")
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    svc.tick()
    svc.tick()

    count = session.scalar(
        sa.select(sa.func.count()).select_from(PipelineRun).where(PipelineRun.pipeline_id == pipeline.id)
    )
    assert count == 1


def test_scheduler_skips_manual_pipelines(session, tenant):
    pipeline = _make_pipeline(session, tenant, schedule_type=ScheduleType.MANUAL, name="manual-skip")
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    svc.tick()

    count = session.scalar(
        sa.select(sa.func.count()).select_from(PipelineRun).where(PipelineRun.pipeline_id == pipeline.id)
    )
    assert count == 0


def test_scheduler_retries_failed_run(session, tenant):
    # FIXED_INTERVAL: its next scheduled run would be in the future, so what is queued is the retry.
    pipeline = _make_pipeline(session, tenant, schedule_type=ScheduleType.FIXED_INTERVAL, name="retry-test")
    failed_run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=pipeline.id,
        status=RunStatus.FAILED,
        attempt=1,
        queued_at=datetime.now(timezone.utc) - timedelta(hours=1),
        completed_at=datetime.now(timezone.utc) - timedelta(minutes=5),
    )
    session.add(failed_run)
    session.commit()

    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    svc.tick()

    retry_run = session.scalar(
        sa.select(PipelineRun).where(
            PipelineRun.pipeline_id == pipeline.id,
            PipelineRun.status == RunStatus.QUEUED,
        )
    )
    assert retry_run is not None
    assert retry_run.attempt == 2
    queued_count = session.scalar(
        sa.select(sa.func.count())
        .select_from(PipelineRun)
        .where(PipelineRun.pipeline_id == pipeline.id, PipelineRun.status == RunStatus.QUEUED)
    )
    assert queued_count == 1


def test_scheduler_does_not_re_retry_after_successful_retry(session, tenant):
    # A FAILED run must not keep spawning retries once a later run exists.
    pipeline = _make_pipeline(session, tenant, schedule_type=ScheduleType.FIXED_INTERVAL, name="retry-once")
    failed_run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=pipeline.id,
        status=RunStatus.FAILED,
        attempt=1,
        queued_at=datetime.now(timezone.utc) - timedelta(hours=1),
        completed_at=datetime.now(timezone.utc) - timedelta(minutes=5),
    )
    session.add(failed_run)
    session.commit()

    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    svc.tick()

    retry = session.scalar(
        sa.select(PipelineRun).where(
            PipelineRun.pipeline_id == pipeline.id,
            PipelineRun.status == RunStatus.QUEUED,
        )
    )
    assert retry is not None
    assert retry.attempt == 2

    # The retry succeeds.
    retry.status = RunStatus.SUCCEEDED
    retry.started_at = datetime.now(timezone.utc)
    retry.completed_at = datetime.now(timezone.utc)
    session.commit()

    svc.tick()

    total = session.scalar(
        sa.select(sa.func.count()).select_from(PipelineRun).where(PipelineRun.pipeline_id == pipeline.id)
    )
    assert total == 2, "Original FAILED run must not spawn another retry after success"


def test_latest_run_breaks_ties_deterministically(session, tenant):
    pipeline = _make_pipeline(session, tenant, schedule_type=ScheduleType.MANUAL, name="tie-break")
    ts = datetime.now(timezone.utc)
    low = PipelineRun(
        id=uuid.UUID(int=1),
        tenant_id=tenant.id,
        pipeline_id=pipeline.id,
        status=RunStatus.FAILED,
        attempt=1,
        queued_at=ts,
    )
    high = PipelineRun(
        id=uuid.UUID(int=2),
        tenant_id=tenant.id,
        pipeline_id=pipeline.id,
        status=RunStatus.FAILED,
        attempt=1,
        queued_at=ts,
    )
    session.add_all([low, high])
    session.commit()

    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    assert svc._latest_run(pipeline.id).id == high.id


def _hold(session, pipeline, end, status):
    from ferryman.enums import ConnectionStatus

    connection_id = pipeline.source_config_id if end == "source" else pipeline.destination_config_id
    session.get(Connection, connection_id).status = ConnectionStatus(status)
    session.commit()


def _runs_of(session, pipeline):
    return session.scalars(sa.select(PipelineRun).where(PipelineRun.pipeline_id == pipeline.id)).all()


@pytest.mark.parametrize("end", ["source", "destination"])
@pytest.mark.parametrize("status", ["PAUSED", "DISABLED"])
def test_scheduler_queues_nothing_for_a_pipeline_whose_connection_is_held(end, status, session, tenant):
    # Nothing runs through a paused or disabled connection (#484); the pipeline's own status is
    # untouched, so it is due again the moment the connection is back.
    pipeline = _make_pipeline(session, tenant)
    _hold(session, pipeline, end, status)

    SchedulerService(session=session, stale_claim_threshold_seconds=600).tick()

    assert _runs_of(session, pipeline) == []
    session.refresh(pipeline)
    assert pipeline.status == PipelineStatus.ACTIVE


def test_scheduler_queues_a_held_pipeline_on_the_tick_after_its_connection_is_back(session, tenant):
    pipeline = _make_pipeline(session, tenant)
    _hold(session, pipeline, "source", "PAUSED")
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    svc.tick()
    assert _runs_of(session, pipeline) == []

    _hold(session, pipeline, "source", "ACTIVE")
    svc.tick()

    assert [r.status for r in _runs_of(session, pipeline)] == [RunStatus.QUEUED]


def test_scheduler_queues_no_retry_while_the_connection_is_held(session, tenant):
    # A run that was in progress when the connection was paused, and failed: its retry waits too.
    pipeline = _make_pipeline(session, tenant)
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.FAILED,
            attempt=1,
            queued_at=datetime.now(timezone.utc) - timedelta(minutes=5),
            completed_at=datetime.now(timezone.utc) - timedelta(minutes=4),
        )
    )
    session.commit()
    _hold(session, pipeline, "destination", "PAUSED")
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)

    svc.tick()
    assert [r.status for r in _runs_of(session, pipeline)] == [RunStatus.FAILED]

    _hold(session, pipeline, "destination", "ACTIVE")
    svc.tick()
    assert sorted(r.attempt for r in _runs_of(session, pipeline)) == [1, 2]


def test_the_insert_itself_refuses_a_pipeline_whose_connection_was_held_since_the_pass_read_it(session, tenant):
    # The pass read its pipelines, and the connection was paused before this one's turn came:
    # the list is not what guards the insert (Copilot's review of #485).
    pipeline = _make_pipeline(session, tenant)
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    _hold(session, pipeline, "source", "PAUSED")

    with patch("ferryman.scheduler.service.log") as log:
        for _ in range(6):
            svc._enqueue_if_due(pipeline)

    assert _runs_of(session, pipeline) == []
    # Not a slot lost to another scheduler: nothing to warn of, however many ticks it is held.
    assert [c for c in log.warning.call_args_list if "refused" in c.args[0]] == []

    _hold(session, pipeline, "source", "ACTIVE")
    svc._enqueue_if_due(pipeline)
    assert [r.status for r in _runs_of(session, pipeline)] == [RunStatus.QUEUED]


def test_a_slot_another_scheduler_took_is_still_a_lost_race(session, tenant):
    pipeline = _make_pipeline(session, tenant)
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    at = datetime.now(timezone.utc) - timedelta(seconds=5)

    assert svc._try_insert_run(pipeline, scheduled_for=at, attempt=1) == "queued"
    assert svc._try_insert_run(pipeline, scheduled_for=at, attempt=1) == "taken"
    assert len(_runs_of(session, pipeline)) == 1


def test_the_queue_age_ignores_a_run_held_by_a_paused_connection(session, tenant):
    pipeline = _make_pipeline(session, tenant, name="held-age")
    _queued(session, tenant, pipeline, age_seconds=3600)
    _hold(session, pipeline, "source", "PAUSED")

    SchedulerService(session=session, stale_claim_threshold_seconds=600).observe_queue()

    assert _metric("ferryman_oldest_queued_run_age_seconds") == 0


def test_scheduler_does_not_retry_config_error_run(session, tenant):
    pipeline = _make_pipeline(session, tenant, schedule_type=ScheduleType.FIXED_INTERVAL, name="config-error-no-retry")
    bad_run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=pipeline.id,
        status=RunStatus.CONFIG_ERROR,
        attempt=1,
        queued_at=datetime.now(timezone.utc) - timedelta(hours=1),
        completed_at=datetime.now(timezone.utc) - timedelta(minutes=5),
    )
    session.add(bad_run)
    session.commit()

    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    svc.tick()

    queued = session.scalar(
        sa.select(sa.func.count())
        .select_from(PipelineRun)
        .where(PipelineRun.pipeline_id == pipeline.id, PipelineRun.status == RunStatus.QUEUED)
    )
    assert queued == 0, "CONFIG_ERROR runs must never be retried"


def test_scheduler_does_not_retry_paused_pipeline(session, tenant):
    pipeline = _make_pipeline(session, tenant, schedule_type=ScheduleType.FIXED_INTERVAL, name="paused-no-retry")
    pipeline.status = PipelineStatus.PAUSED
    failed_run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=pipeline.id,
        status=RunStatus.FAILED,
        attempt=1,
        queued_at=datetime.now(timezone.utc) - timedelta(hours=1),
        completed_at=datetime.now(timezone.utc) - timedelta(minutes=5),
    )
    session.add(failed_run)
    session.commit()

    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    svc.tick()

    queued = session.scalar(
        sa.select(sa.func.count())
        .select_from(PipelineRun)
        .where(PipelineRun.pipeline_id == pipeline.id, PipelineRun.status == RunStatus.QUEUED)
    )
    assert queued == 0, "paused pipeline must not be retried"


def test_scheduler_sweeps_stale_claims(session, tenant):
    pipeline = _make_pipeline(session, tenant, name="stale-sweep")
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=pipeline.id,
        status=RunStatus.CLAIMED,
        queued_at=datetime.now(timezone.utc),
        worker_id="dead-worker",
    )
    session.add(run)
    session.flush()
    stale_claim = RunClaim(
        run_id=run.id,
        worker_id="dead-worker",
        claimed_at=datetime.now(timezone.utc) - timedelta(seconds=700),
    )
    session.add(stale_claim)
    session.commit()

    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    svc.tick()

    session.refresh(run)
    assert run.status == RunStatus.QUEUED
    claim = session.get(RunClaim, run.id)
    assert claim is None


def _stale_claimed_run(session, tenant, status=RunStatus.RUNNING, name="stale"):
    pipeline = _make_pipeline(session, tenant, name=name)
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=pipeline.id,
        status=status,
        queued_at=datetime.now(timezone.utc),
        worker_id="dead-worker",
        claim_token=uuid.uuid4(),
    )
    session.add(run)
    session.flush()
    session.add(
        RunClaim(
            run_id=run.id,
            worker_id="dead-worker",
            claimed_at=datetime.now(timezone.utc) - timedelta(seconds=700),
        )
    )
    session.commit()
    return run


def test_the_sweep_waits_out_its_grace_after_the_database_was_unreachable(session, tenant, monkeypatch):
    # While the control plane was away the workers' heartbeats failed with the scheduler's
    # ticks, so every claim looked stale when it came back, and the first tick reclaimed live
    # runs before any worker's next beat (#249).
    from ferryman.scheduler import service

    clock = {"now": 1000.0}
    monkeypatch.setattr(service.time, "monotonic", lambda: clock["now"])
    run = _stale_claimed_run(session, tenant)
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600, sweep_grace_seconds=300)

    svc.tick()
    clock["now"] += 299
    svc.tick()
    session.refresh(run)
    assert run.status == RunStatus.RUNNING and session.get(RunClaim, run.id) is not None

    # A failed tick starts the wait again.
    monkeypatch.setattr(svc, "_enqueue_due_runs", lambda: (_ for _ in ()).throw(RuntimeError("database gone")))
    with pytest.raises(RuntimeError):
        svc.tick()
    monkeypatch.undo()
    monkeypatch.setattr(service.time, "monotonic", lambda: clock["now"])
    clock["now"] += 10
    svc.tick()
    session.refresh(run)
    assert run.status == RunStatus.RUNNING

    # Still stale once the grace has passed: its worker really is gone.
    clock["now"] += 300
    svc.tick()
    session.refresh(run)
    assert run.status == RunStatus.QUEUED and session.get(RunClaim, run.id) is None


def test_a_long_gap_between_good_ticks_starts_the_wait_again(session, tenant, monkeypatch):
    # A tick blocked on the database for longer than the grace has seen nothing in that time,
    # though it raised nothing (review of #343).
    from ferryman.scheduler import service

    clock = {"now": 1000.0}
    monkeypatch.setattr(service.time, "monotonic", lambda: clock["now"])
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600, sweep_grace_seconds=300)
    svc.tick()
    clock["now"] += 400
    run = _stale_claimed_run(session, tenant)
    svc.tick()
    session.refresh(run)
    assert run.status == RunStatus.RUNNING
    clock["now"] += 300
    svc.tick()
    session.refresh(run)
    assert run.status == RunStatus.QUEUED


def test_ticks_spaced_wider_than_the_grace_still_sweep(session, tenant, monkeypatch):
    # A 60-second interval beside a 30-second grace: every healthy tick looked like a long gap,
    # the wait began again each time, and a dead worker's run was never reclaimed (review of #343).
    from ferryman.scheduler import service

    clock = {"now": 1000.0}
    monkeypatch.setattr(service.time, "monotonic", lambda: clock["now"])
    run = _stale_claimed_run(session, tenant)
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=60, sweep_grace_seconds=30)
    svc._interval = 60
    svc.tick()
    session.refresh(run)
    assert run.status == RunStatus.RUNNING
    clock["now"] += 60
    svc.tick()
    session.refresh(run)
    assert run.status == RunStatus.QUEUED


def test_a_tick_that_sat_blocked_longer_than_the_grace_starts_the_wait_again(session, tenant, monkeypatch):
    # It raised nothing, so the wait it had already served stood, and the next tick swept ten
    # seconds after the database answered (review of #343).
    from ferryman.scheduler import service

    clock = {"now": 1000.0}
    monkeypatch.setattr(service.time, "monotonic", lambda: clock["now"])
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600, sweep_grace_seconds=300)
    svc._interval = 10
    svc.tick()
    clock["now"] += 310
    svc.tick()

    clock["now"] += 10
    real = svc._enqueue_due_runs
    monkeypatch.setattr(svc, "_enqueue_due_runs", lambda: (clock.__setitem__("now", clock["now"] + 700), real())[1])
    svc.tick()
    monkeypatch.setattr(svc, "_enqueue_due_runs", real)

    run = _stale_claimed_run(session, tenant)
    clock["now"] += 10
    svc.tick()
    session.refresh(run)
    assert run.status == RunStatus.RUNNING
    clock["now"] += 300
    svc.tick()
    session.refresh(run)
    assert run.status == RunStatus.QUEUED


def test_a_claim_refreshed_during_the_grace_is_left_alone(session, tenant, monkeypatch):
    from ferryman.scheduler import service

    clock = {"now": 1000.0}
    monkeypatch.setattr(service.time, "monotonic", lambda: clock["now"])
    run = _stale_claimed_run(session, tenant)
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600, sweep_grace_seconds=300)
    svc.tick()
    # The worker's heartbeat, back with the database.
    session.execute(sa.update(RunClaim).where(RunClaim.run_id == run.id).values(claimed_at=datetime.now(timezone.utc)))
    session.commit()
    clock["now"] += 300
    svc.tick()
    session.refresh(run)
    assert run.status == RunStatus.RUNNING and session.get(RunClaim, run.id) is not None


def test_sweep_revokes_the_claim_token(session, tenant):
    run = _stale_claimed_run(session, tenant)
    SchedulerService(session=session, stale_claim_threshold_seconds=600).tick()
    session.refresh(run)
    assert run.status == RunStatus.QUEUED
    assert run.claim_token is None, "the old owner's fenced writes must stop matching"


def test_sweep_does_not_requeue_a_run_that_finished_meanwhile(session, tenant, monkeypatch):
    # The sweep reads the run, then writes. A worker committing SUCCEEDED in between must win.
    run = _stale_claimed_run(session, tenant, name="finished")
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    real_get = session.get

    def get_then_finish(model, ident, *a, **kw):
        obj = real_get(model, ident, *a, **kw)
        if model is PipelineRun and ident == run.id:
            # The worker's commit lands after the sweep loaded the row; the loaded object
            # still says RUNNING.
            session.execute(
                sa.update(PipelineRun)
                .where(PipelineRun.id == run.id)
                .values(status=RunStatus.SUCCEEDED)
                .execution_options(synchronize_session=False)
            )
        return obj

    monkeypatch.setattr(session, "get", get_then_finish)
    svc._sweep_stale_claims()
    monkeypatch.undo()
    session.expire_all()
    assert session.get(PipelineRun, run.id).status == RunStatus.SUCCEEDED


def test_sweep_leaves_a_claim_the_heartbeat_refreshed_after_it_was_selected(session, tenant, monkeypatch):
    # The sweep selects stale claims, then reclaims each. A heartbeat landing in between makes
    # the claim live again; reclaiming it re-queued a run that is still merging, and deleting
    # the claim let a second worker take it.
    run = _stale_claimed_run(session, tenant, name="alive")
    token = run.claim_token
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    real_scalars = session.scalars
    calls = []

    def select_then_beat(*a, **kw):
        result = real_scalars(*a, **kw)
        if not calls:
            calls.append(1)
            rows = result.all()
            result = MagicMock(all=lambda: rows)
            session.execute(
                sa.update(RunClaim)
                .where(RunClaim.run_id == run.id)
                .values(claimed_at=datetime.now(timezone.utc))
                .execution_options(synchronize_session=False)
            )
        return result

    monkeypatch.setattr(session, "scalars", select_then_beat)
    svc._sweep_stale_claims()
    monkeypatch.undo()
    session.expire_all()
    reread = session.get(PipelineRun, run.id)
    assert (reread.status, reread.claim_token) == (RunStatus.RUNNING, token)
    assert session.get(RunClaim, run.id) is not None


def test_one_bad_schedule_config_does_not_stop_the_others(session, tenant):
    # Rows written before the API validated schedule_config: a tick that raised on one of
    # them stopped scheduling for every tenant, and the process exited.
    bad = _make_pipeline(session, tenant, schedule_type=ScheduleType.FIXED_INTERVAL, name="bad")
    bad.schedule_config = {"interval_seconds": "1h"}
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=bad.id,
            status=RunStatus.SUCCEEDED,
            queued_at=datetime.now(timezone.utc),
            started_at=datetime.now(timezone.utc),
            completed_at=datetime.now(timezone.utc),
        )
    )
    good = _make_pipeline(session, tenant, schedule_type=ScheduleType.FIXED_INTERVAL, name="good")
    session.commit()

    SchedulerService(session=session).tick()

    queued = session.scalar(
        sa.select(sa.func.count())
        .select_from(PipelineRun)
        .where(PipelineRun.pipeline_id == good.id, PipelineRun.status == RunStatus.QUEUED)
    )
    assert queued == 1


def test_run_loop_survives_a_failing_tick(session, monkeypatch):
    svc = SchedulerService(session=session)
    calls = []

    def tick():
        calls.append(1)
        raise RuntimeError("database went away")

    monkeypatch.setattr(svc, "tick", tick)
    flag = _OneShotFlag()
    flag._calls = -3  # two iterations
    svc.run(interval_seconds=0, shutdown=flag)
    assert len(calls) >= 2


def test_sweep_counts_a_reclaim_as_an_attempt(session, tenant):
    # M-18: a run that killed its worker (OOM) was re-queued by every sweep forever, with
    # the same attempt number, bypassing max_retries and blocking the pipeline.
    run = _stale_claimed_run(session, tenant, name="crashy")
    SchedulerService(session=session, stale_claim_threshold_seconds=600).tick()
    session.refresh(run)
    assert run.status == RunStatus.QUEUED
    assert run.attempt == 2


def test_sweep_fails_a_run_that_exhausted_its_retries(session, tenant):
    run = _stale_claimed_run(session, tenant, name="exhausted")
    pipeline = session.get(Pipeline, run.pipeline_id)
    run.attempt = pipeline.max_retries + 1
    session.commit()
    SchedulerService(session=session, stale_claim_threshold_seconds=600).tick()
    session.refresh(run)
    assert run.status == RunStatus.FAILED
    assert "stopped responding" in run.error_message
    assert run.completed_at is not None


def _statements_per_tick(session):
    from sqlalchemy import event

    count = {"n": 0}

    def before(*_):
        count["n"] += 1

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", before)
    try:
        SchedulerService(session=session).tick()
    finally:
        event.remove(engine, "before_cursor_execute", before)
    return count["n"]


def test_retry_scan_does_not_grow_with_run_history(session, tenant):
    # M-26: every tick loaded every FAILED run ever recorded, plus 2-3 queries for each.
    pipeline = _make_pipeline(session, tenant, schedule_type=ScheduleType.MANUAL, name="history")
    now = datetime.now(timezone.utc)
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.SUCCEEDED,
            queued_at=now,
            completed_at=now,
        )
    )
    session.commit()
    baseline = _statements_per_tick(session)
    for i in range(40):
        session.add(
            PipelineRun(
                id=uuid.uuid4(),
                tenant_id=tenant.id,
                pipeline_id=pipeline.id,
                status=RunStatus.FAILED,
                queued_at=now - timedelta(days=1, minutes=i),
                completed_at=now - timedelta(days=1),
            )
        )
    session.commit()
    assert _statements_per_tick(session) == baseline


def test_a_failed_run_with_retries_left_gets_its_backoff_not_a_fresh_scheduled_run(session, tenant):
    # L-01: the scheduled pass ran first and, with the SLA already breached, queued
    # attempt=1 immediately, so retry backoff and max_retries never applied.
    pipeline = _make_pipeline(session, tenant, name="retry-first")  # SLA_DRIVEN, sla 3600s
    now = datetime.now(timezone.utc)
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.FAILED,
            attempt=1,
            queued_at=now - timedelta(minutes=60),
            started_at=now - timedelta(minutes=59),
            completed_at=now,
        )
    )
    session.commit()

    SchedulerService(session=session).tick()

    queued = session.scalars(
        sa.select(PipelineRun).where(PipelineRun.pipeline_id == pipeline.id, PipelineRun.status == RunStatus.QUEUED)
    ).all()
    assert len(queued) == 1
    assert queued[0].attempt == 2
    scheduled_for = queued[0].scheduled_for.replace(tzinfo=timezone.utc)
    assert scheduled_for >= now + timedelta(seconds=pipeline.retry_delay_seconds)


def test_scheduled_runs_resume_once_retries_are_exhausted(session, tenant):
    pipeline = _make_pipeline(session, tenant, name="retries-done")
    now = datetime.now(timezone.utc)
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.FAILED,
            attempt=pipeline.max_retries + 1,
            queued_at=now - timedelta(minutes=60),
            started_at=now - timedelta(minutes=59),
            completed_at=now,
        )
    )
    session.commit()

    SchedulerService(session=session).tick()

    queued = session.scalars(
        sa.select(PipelineRun).where(PipelineRun.pipeline_id == pipeline.id, PipelineRun.status == RunStatus.QUEUED)
    ).all()
    assert [r.attempt for r in queued] == [1]


def _finish_all(session, pipeline):
    session.execute(
        sa.update(PipelineRun)
        .where(PipelineRun.pipeline_id == pipeline.id, PipelineRun.status == RunStatus.QUEUED)
        .values(status=RunStatus.SUCCEEDED, completed_at=datetime.now(timezone.utc))
    )
    session.commit()


def _run_count(session, pipeline):
    return session.scalar(
        sa.select(sa.func.count()).select_from(PipelineRun).where(PipelineRun.pipeline_id == pipeline.id)
    )


@pytest.mark.parametrize("schedule_type", [ScheduleType.SLA_DRIVEN, ScheduleType.FIXED_INTERVAL])
def test_a_second_scheduler_with_a_stale_view_cannot_requeue_a_first_run(session, tenant, schedule_type):
    # L-02: due runs were scheduled_for=now, which never repeats, so the dedup index never
    # fired. A scheduler that read "no runs yet" before another one's run finished queued a
    # second first run. The slot is now derived from state every scheduler sees alike.
    pipeline = _make_pipeline(session, tenant, schedule_type=schedule_type)
    SchedulerService(session=session, stale_claim_threshold_seconds=600)._enqueue_if_due(pipeline)
    _finish_all(session, pipeline)

    stale = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    with patch.object(stale, "_latest_run", return_value=None):
        stale._enqueue_if_due(pipeline)

    assert _run_count(session, pipeline) == 1


def test_a_second_scheduler_with_a_stale_view_cannot_requeue_a_breached_sla_run(session, tenant):
    pipeline = _make_pipeline(session, tenant)
    old = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=pipeline.id,
        status=RunStatus.SUCCEEDED,
        queued_at=datetime.now(timezone.utc) - timedelta(hours=5),
        started_at=datetime.now(timezone.utc) - timedelta(hours=5),
        completed_at=datetime.now(timezone.utc) - timedelta(hours=5),
    )
    session.add(old)
    session.commit()
    SchedulerService(session=session, stale_claim_threshold_seconds=600)._enqueue_if_due(pipeline)
    assert _run_count(session, pipeline) == 2
    _finish_all(session, pipeline)

    stale = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    with patch.object(stale, "_latest_run", return_value=old):
        stale._enqueue_if_due(pipeline)

    assert _run_count(session, pipeline) == 2


def test_one_failing_claim_does_not_stop_the_sweep_or_the_retry_pass(session, tenant, mocker):
    # The sweep had no per-claim isolation and ran before the retry pass: one claim whose
    # reclaim raised aborted the loop, rolled nothing forward, and skipped the retry pass,
    # on every tick, for every tenant.
    bad = _stale_claimed_run(session, tenant, name="bad")
    good = _stale_claimed_run(session, tenant, name="good")
    import ferryman.scheduler.service as service

    real = service.reclaim_run

    def flaky(sess, run):
        if run.id == bad.id:
            raise RuntimeError("boom")
        return real(sess, run)

    mocker.patch.object(service, "reclaim_run", side_effect=flaky)
    log = mocker.patch.object(service, "log")
    retries = mocker.spy(SchedulerService, "_enqueue_due_runs")

    SchedulerService(session=session, stale_claim_threshold_seconds=600).tick()

    session.expire_all()
    assert session.get(PipelineRun, good.id).status == RunStatus.QUEUED
    assert session.get(PipelineRun, bad.id).status == RunStatus.RUNNING
    assert session.get(RunClaim, bad.id) is not None, "the failed claim is left for the next tick"
    log.exception.assert_called()
    retries.assert_called_once()


def test_a_non_unique_integrity_error_is_not_swallowed(session, tenant):
    # Every IntegrityError was dropped as if another scheduler had won the slot, so a
    # foreign-key or NOT NULL failure meant a pipeline that silently never ran.
    from sqlalchemy.exc import IntegrityError

    # A pipeline that exists, as the pass read it under a tenant that does not: the run's own
    # foreign key refuses it.
    real = _make_pipeline(session, tenant, name="fk")
    orphan = Pipeline(id=real.id, tenant_id=uuid.uuid4(), name="orphan")
    svc = SchedulerService(session=session)
    with pytest.raises(IntegrityError):
        svc._try_insert_run(orphan, scheduled_for=datetime.now(timezone.utc), attempt=1)


def test_a_pipeline_deleted_since_the_pass_read_it_is_queued_nothing(session, tenant):
    gone = Pipeline(id=uuid.uuid4(), tenant_id=tenant.id, name="gone")
    svc = SchedulerService(session=session)

    assert svc._try_insert_run(gone, scheduled_for=datetime.now(timezone.utc), attempt=1) == "held"
    assert session.scalars(sa.select(PipelineRun).where(PipelineRun.pipeline_id == gone.id)).all() == []


def _queued_retry(session, pipeline):
    return session.scalars(
        sa.select(PipelineRun).where(PipelineRun.pipeline_id == pipeline.id, PipelineRun.status == RunStatus.QUEUED)
    ).one()


def test_retry_backoff_counts_from_the_failure_not_from_when_the_scheduler_noticed(session, tenant):
    # The slot was now + delay, so a scheduler that was down or slow added its lag to the
    # backoff, and two schedulers picked different slots for one retry (L-02: a slot must
    # derive from state every scheduler sees alike, never from now).
    pipeline = _make_pipeline(session, tenant, schedule_type=ScheduleType.FIXED_INTERVAL, name="retry-anchor")
    completed = datetime.now(timezone.utc) - timedelta(hours=1)
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.FAILED,
            attempt=1,
            queued_at=completed - timedelta(minutes=5),
            completed_at=completed,
        )
    )
    session.commit()

    SchedulerService(session=session).tick()

    scheduled_for = _queued_retry(session, pipeline).scheduled_for.replace(tzinfo=timezone.utc)
    assert scheduled_for == completed + timedelta(seconds=pipeline.retry_delay_seconds)
    assert scheduled_for < datetime.now(timezone.utc), "already due: the backoff has long passed"


def test_retry_backoff_falls_back_to_queued_at_without_a_completion_time(session, tenant):
    pipeline = _make_pipeline(session, tenant, schedule_type=ScheduleType.FIXED_INTERVAL, name="retry-no-completed")
    queued = datetime.now(timezone.utc) - timedelta(hours=1)
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.FAILED,
            attempt=1,
            queued_at=queued,
            completed_at=None,
        )
    )
    session.commit()

    SchedulerService(session=session).tick()

    scheduled_for = _queued_retry(session, pipeline).scheduled_for.replace(tzinfo=timezone.utc)
    assert scheduled_for == queued + timedelta(seconds=pipeline.retry_delay_seconds)


def _statements_during(session, fn):
    from sqlalchemy import event

    count = {"n": 0}

    def before(*_):
        count["n"] += 1

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", before)
    try:
        fn()
    finally:
        event.remove(engine, "before_cursor_execute", before)
    return count["n"]


def test_the_scheduled_pass_costs_one_query_per_pipeline_plus_the_list(session, tenant):
    # Each pipeline cost a latest-run query and a separate active-run COUNT. At most one run
    # per pipeline is active and it is always the newest, so the latest run already answers it.
    pipelines = [
        _make_pipeline(session, tenant, schedule_type=ScheduleType.FIXED_INTERVAL, name=f"p{i}") for i in range(6)
    ]
    now = datetime.now(timezone.utc)
    for p in pipelines:
        session.add(
            PipelineRun(
                id=uuid.uuid4(),
                tenant_id=tenant.id,
                pipeline_id=p.id,
                status=RunStatus.SUCCEEDED,
                queued_at=now,
                started_at=now,
                completed_at=now,
            )
        )
    session.commit()

    svc = SchedulerService(session=session)
    n = _statements_during(session, svc._enqueue_due_runs)

    assert n <= 1 + len(pipelines)


def test_a_tick_reads_each_pipelines_latest_run_once(session, tenant):
    # #135: the scheduled pass and the retry pass each loaded every active pipeline and its
    # latest run, two of each per tick.
    pipelines = [
        _make_pipeline(session, tenant, schedule_type=ScheduleType.FIXED_INTERVAL, name=f"t{i}") for i in range(6)
    ]
    now = datetime.now(timezone.utc)
    for p in pipelines:
        session.add(
            PipelineRun(
                id=uuid.uuid4(),
                tenant_id=tenant.id,
                pipeline_id=p.id,
                status=RunStatus.SUCCEEDED,
                queued_at=now,
                started_at=now,
                completed_at=now,
            )
        )
    session.commit()

    n = _statements_during(session, SchedulerService(session=session).tick)

    # The stale-claim sweep's two statements (claims, SQL steps), the pipeline list, one latest
    # run each, then the jobs with a schedule and the job runs under way.
    assert n <= 5 + len(pipelines)


def test_an_active_latest_run_stops_a_due_pipeline_from_queueing_another(session, tenant, mocker):
    # Guards the inference above: with a RUNNING run the pipeline is long overdue by its
    # interval, yet no insert is even attempted.
    pipeline = _make_pipeline(session, tenant, schedule_type=ScheduleType.FIXED_INTERVAL, name="busy")
    pipeline.schedule_config = {"interval_seconds": 60}
    long_ago = datetime.now(timezone.utc) - timedelta(hours=2)
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.RUNNING,
            queued_at=long_ago,
            started_at=long_ago,
            worker_id="w",
            claim_token=uuid.uuid4(),
        )
    )
    session.commit()
    insert = mocker.spy(SchedulerService, "_try_insert_run")

    SchedulerService(session=session)._enqueue_due_runs()

    insert.assert_not_called()


def _metric(name, **labels):
    from prometheus_client import REGISTRY

    return REGISTRY.get_sample_value(name, labels) or 0


def _queued(session, tenant, pipeline, *, age_seconds, scheduled_in_seconds=None, status=RunStatus.QUEUED):
    now = datetime.now(timezone.utc)
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=pipeline.id,
        status=status,
        queued_at=now - timedelta(seconds=age_seconds),
        scheduled_for=None if scheduled_in_seconds is None else now + timedelta(seconds=scheduled_in_seconds),
    )
    session.add(run)
    session.commit()
    return run


def test_a_queued_scheduled_run_is_counted(session, tenant):
    _make_pipeline(session, tenant, name="counted")
    before = _metric("ferryman_runs_enqueued_total", kind="scheduled")
    SchedulerService(session=session, stale_claim_threshold_seconds=600).tick()
    assert _metric("ferryman_runs_enqueued_total", kind="scheduled") == before + 1


def test_a_slot_another_scheduler_already_took_is_not_counted(session, tenant):
    _make_pipeline(session, tenant, name="taken")
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    svc.tick()
    before = _metric("ferryman_runs_enqueued_total", kind="scheduled")
    svc.tick()
    assert _metric("ferryman_runs_enqueued_total", kind="scheduled") == before


def test_a_slot_refused_tick_after_tick_is_said_once(session, tenant, mocker):
    # A run stamped by a clock ahead of the scheduler's stays "the latest" after the retry the
    # scheduler queued has succeeded, so the same retry slot is planned and refused on every
    # tick and the pipeline is never scheduled again, without a line logged (#251).
    pipeline = _make_pipeline(session, tenant, schedule_type=ScheduleType.FIXED_INTERVAL, name="skewed")
    ahead = datetime.now(timezone.utc) + timedelta(seconds=30)
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.FAILED,
            attempt=1,
            queued_at=ahead,
            completed_at=ahead,
            error_message="boom",
        )
    )
    session.commit()
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    svc.tick()
    retry = session.scalars(
        sa.select(PipelineRun).where(PipelineRun.pipeline_id == pipeline.id, PipelineRun.attempt == 2)
    ).one()
    retry.status = RunStatus.SUCCEEDED
    session.commit()

    log = mocker.patch("ferryman.scheduler.service.log")
    for _ in range(5):
        svc.tick()
    warnings = [c for c in log.warning.call_args_list if "refused" in c.args[0]]
    assert len(warnings) == 1 and warnings[0].args[1] == pipeline.id


def test_a_failed_tick_is_counted_and_a_good_one_timestamped(session):
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    errors = _metric("ferryman_scheduler_tick_errors_total")
    with (
        patch.object(svc, "tick", side_effect=RuntimeError("database is down")),
        patch("ferryman.scheduler.service.log"),
    ):
        svc.run(interval_seconds=0, shutdown=_OneShotFlag())
    assert _metric("ferryman_scheduler_tick_errors_total") == errors + 1

    started = datetime.now(timezone.utc).timestamp()
    svc.run(interval_seconds=0, shutdown=_OneShotFlag())
    assert _metric("ferryman_scheduler_last_tick_timestamp_seconds") >= started


def test_the_queue_gauges_count_active_runs_and_age_the_oldest_claimable_one(session, tenant):
    a = _make_pipeline(session, tenant, name="queue-a")
    b = _make_pipeline(session, tenant, name="queue-b")
    c = _make_pipeline(session, tenant, name="queue-c")
    _queued(session, tenant, a, age_seconds=120)
    # A retry waiting out its backoff is queued but no worker may claim it yet: it would
    # read as workers falling behind.
    _queued(session, tenant, b, age_seconds=900, scheduled_in_seconds=300)
    _queued(session, tenant, c, age_seconds=5, status=RunStatus.RUNNING)

    SchedulerService(session=session, stale_claim_threshold_seconds=600).observe_queue()

    assert _metric("ferryman_runs_active", status="QUEUED") == 2
    assert _metric("ferryman_runs_active", status="RUNNING") == 1
    assert _metric("ferryman_runs_active", status="MERGING") == 0
    assert 120 <= _metric("ferryman_oldest_queued_run_age_seconds") < 130


def test_the_queue_age_counts_a_retry_from_when_it_was_due(session, tenant):
    # Its backoff is no wait for a worker: an hour's looked like workers an hour behind.
    p = _make_pipeline(session, tenant, name="queue-retry")
    _queued(session, tenant, p, age_seconds=3600, scheduled_in_seconds=-20)

    SchedulerService(session=session, stale_claim_threshold_seconds=600).observe_queue()

    assert 20 <= _metric("ferryman_oldest_queued_run_age_seconds") < 30


def _on_one_limited_source(session, tenant, limit):
    held = _make_pipeline(session, tenant, name="limit-held")
    waiting = _make_pipeline(session, tenant, name="limit-waiting")
    waiting.source_config_id = held.source_config_id
    session.get(Connection, held.source_config_id).max_concurrent_runs = limit
    session.commit()
    return held, waiting


def test_the_queue_age_ignores_a_run_waiting_on_its_connections_limit(session, tenant):
    # It waits on a setting the operator chose, not on workers: no number of them would start it.
    held, waiting = _on_one_limited_source(session, tenant, limit=1)
    _queued(session, tenant, held, age_seconds=30, status=RunStatus.RUNNING)
    _queued(session, tenant, waiting, age_seconds=3600)

    SchedulerService(session=session, stale_claim_threshold_seconds=600).observe_queue()

    assert _metric("ferryman_runs_active", status="QUEUED") == 1
    assert _metric("ferryman_oldest_queued_run_age_seconds") == 0


def test_the_queue_age_counts_a_run_its_connections_limit_has_room_for(session, tenant):
    held, waiting = _on_one_limited_source(session, tenant, limit=2)
    _queued(session, tenant, held, age_seconds=30, status=RunStatus.RUNNING)
    _queued(session, tenant, waiting, age_seconds=3600)

    SchedulerService(session=session, stale_claim_threshold_seconds=600).observe_queue()

    assert 3600 <= _metric("ferryman_oldest_queued_run_age_seconds") < 3610


def test_an_empty_queue_has_no_oldest_run(session):
    SchedulerService(session=session, stale_claim_threshold_seconds=600).observe_queue()
    assert _metric("ferryman_oldest_queued_run_age_seconds") == 0
    assert _metric("ferryman_runs_active", status="QUEUED") == 0


def test_a_reclaimed_stale_claim_is_counted(session, tenant):
    _stale_claimed_run(session, tenant, name="stale-counted")
    before = _metric("ferryman_stale_claims_reclaimed_total")
    SchedulerService(session=session, stale_claim_threshold_seconds=600).tick()
    assert _metric("ferryman_stale_claims_reclaimed_total") == before + 1


def _old_runs(session, pipeline, count, days_ago=200):
    for i in range(count):
        session.add(
            PipelineRun(
                id=uuid.uuid4(),
                pipeline_id=pipeline.id,
                tenant_id=pipeline.tenant_id,
                status=RunStatus.SUCCEEDED,
                queued_at=datetime.now(timezone.utc) - timedelta(days=days_ago, minutes=i),
            )
        )
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            pipeline_id=pipeline.id,
            tenant_id=pipeline.tenant_id,
            status=RunStatus.SUCCEEDED,
            queued_at=datetime.now(timezone.utc),
        )
    )
    session.commit()


def test_retention_off_purges_nothing(session, tenant):
    p = _make_pipeline(session, tenant, ScheduleType.MANUAL, name="keep")
    _old_runs(session, p, 3)
    SchedulerService(session=session, run_retention_days=0).purge_history(now=0)
    assert _run_count(session, p) == 4


def test_purge_counts_what_it_deleted(session, tenant):
    from prometheus_client import REGISTRY

    p = _make_pipeline(session, tenant, ScheduleType.MANUAL, name="purge")
    _old_runs(session, p, 3)
    labels = {"table": "pipeline_runs"}
    before = REGISTRY.get_sample_value("ferryman_history_purged_total", labels) or 0
    with patch("ferryman.scheduler.service.log"):
        SchedulerService(session=session, run_retention_days=90).purge_history(now=0)
    assert _run_count(session, p) == 1
    assert REGISTRY.get_sample_value("ferryman_history_purged_total", labels) - before == 3


def test_purge_rests_an_hour_once_caught_up_and_keeps_going_while_behind(session, tenant, mocker):
    p = _make_pipeline(session, tenant, ScheduleType.MANUAL, name="pace")
    _old_runs(session, p, 3)
    mocker.patch("ferryman.scheduler.service.PURGE_BATCH", 2)
    purge = mocker.patch(
        "ferryman.scheduler.service.purge_runs",
        side_effect=[2, 1, 0],
    )
    svc = SchedulerService(session=session, run_retention_days=90)
    with patch("ferryman.scheduler.service.log"):
        svc.purge_history(now=0)  # a full batch: go again next tick
        svc.purge_history(now=10)  # caught up
        svc.purge_history(now=3000)  # inside the hour: no query
        svc.purge_history(now=3700)
    assert purge.call_count == 3


def test_a_failing_purge_is_logged_and_does_not_stop_the_tick(session, tenant, mocker):
    p = _make_pipeline(session, tenant, name="purge-fails")
    mocker.patch("ferryman.scheduler.service.purge_runs", side_effect=RuntimeError("lock timeout"))
    log = mocker.patch("ferryman.scheduler.service.log")
    svc = SchedulerService(session=session, run_retention_days=90)

    svc.run(interval_seconds=0, shutdown=_OneShotFlag())

    log.exception.assert_called_once()
    assert _run_count(session, p) == 1


def test_slas_are_checked_once_a_minute_and_a_failure_is_contained(session, mocker):
    check = mocker.patch("ferryman.scheduler.service.check_sla", side_effect=[RuntimeError("x"), None])
    log = mocker.patch("ferryman.scheduler.service.log")
    svc = SchedulerService(session=session)
    svc.check_slas(now=0)
    svc.check_slas(now=30)
    svc.check_slas(now=61)
    assert check.call_count == 2
    log.exception.assert_called_once()


def test_key_expiry_is_checked_hourly_and_a_failure_is_contained(session, mocker):
    check = mocker.patch("ferryman.scheduler.service.check_key_expiry", side_effect=[RuntimeError("x"), None])
    log = mocker.patch("ferryman.scheduler.service.log")
    svc = SchedulerService(session=session)
    svc.check_key_expiry(now=0)
    svc.check_key_expiry(now=3599)
    svc.check_key_expiry(now=3600)
    assert check.call_count == 2
    log.exception.assert_called_once()


def test_the_alert_gauges_count_pending_deliveries_and_age_the_oldest(session, tenant):
    from ferryman.db.models.alert import AlertDelivery

    for minutes_ago, status in ((30, "pending"), (5, "pending"), (90, "sent")):
        session.add(
            AlertDelivery(
                tenant_id=tenant.id,
                channel_name="ops",
                event="run_failed",
                payload={"text": "t"},
                status=status,
                attempts=1,
                next_attempt_at=datetime.now(timezone.utc),
                created_at=datetime.now(timezone.utc) - timedelta(minutes=minutes_ago),
            )
        )
    session.commit()
    SchedulerService(session=session).observe_queue()
    assert _metric("ferryman_alerts_pending") == 2
    assert 1795 <= _metric("ferryman_oldest_pending_alert_age_seconds") < 1810


def test_a_run_that_stopped_at_its_cap_is_carried_on_at_once_manual_included(session, tenant):
    # A capped run left where it stopped in its checkpoint: the next part is queued now, slotted
    # on that run's end, and counted as a continuation, not a scheduled run.
    pipeline = _make_pipeline(session, tenant, schedule_type=ScheduleType.MANUAL, name="capped")
    done = datetime.now(timezone.utc) - timedelta(seconds=5)
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.SUCCEEDED,
            queued_at=done - timedelta(minutes=1),
            started_at=done - timedelta(minutes=1),
            completed_at=done,
            checkpoint_data={"cursor_column": "u", "cursor_value": "x", "resume": {"cursor": "x", "key": [1]}},
        )
    )
    session.commit()
    before = _metric("ferryman_runs_enqueued_total", kind="continue")
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    svc.tick()
    svc.tick()
    queued = session.scalars(
        sa.select(PipelineRun).where(PipelineRun.pipeline_id == pipeline.id, PipelineRun.status == RunStatus.QUEUED)
    ).all()
    assert len(queued) == 1 and queued[0].attempt == 1
    assert queued[0].scheduled_for.replace(tzinfo=timezone.utc) == done
    assert _metric("ferryman_runs_enqueued_total", kind="continue") - before == 1


def test_an_idle_scheduler_leaves_its_sleep_promptly_after_a_stop_request(session):
    # As the worker's: one time.sleep(interval) resumes after the signal handler returns, so
    # SIGTERM between ticks left the process lingering for the whole interval.
    import threading
    import time

    from ferryman.worker.signals import ShutdownFlag

    flag = ShutdownFlag()
    threading.Timer(0.2, flag.set).start()
    started = time.monotonic()
    SchedulerService(session=session).run(interval_seconds=5, shutdown=flag)
    assert time.monotonic() - started < 2.5


def _timed_pipeline(session, tenant, name, created_at):
    pipeline = _make_pipeline(session, tenant, ScheduleType.MANUAL, name=name)
    pipeline.schedule_type = ScheduleType.TIME_OF_DAY
    pipeline.schedule_config = {"times": ["02:00"], "time_zone": "UTC"}
    pipeline.created_at = created_at
    session.commit()
    return pipeline


def test_a_timed_pipeline_is_queued_once_for_a_set_time_that_has_come(session, tenant):
    # Made two days ago: 02:00 has come twice since, and the pipeline runs once, for the first.
    now = datetime.now(timezone.utc)
    made = now - timedelta(days=2)
    pipeline = _timed_pipeline(session, tenant, "timed-due", made)
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)

    svc.tick()
    svc.tick()

    runs = session.scalars(sa.select(PipelineRun).where(PipelineRun.pipeline_id == pipeline.id)).all()
    slot = runs[0].scheduled_for.replace(tzinfo=timezone.utc)
    assert len(runs) == 1
    assert (slot.hour, slot.minute, slot.second) == (2, 0, 0)
    assert made < slot <= made + timedelta(days=1)

    runs[0].status = RunStatus.SUCCEEDED
    runs[0].completed_at = now
    session.commit()
    svc.tick()

    assert session.scalar(sa.select(sa.func.count()).select_from(PipelineRun)) == 1


def test_a_timed_pipeline_is_not_queued_before_its_first_set_time(session, tenant):
    pipeline = _timed_pipeline(session, tenant, "timed-waiting", datetime.now(timezone.utc))
    # A set time a minute from now would make this a race; one that has just passed can't.
    just_passed = datetime.now(timezone.utc) - timedelta(minutes=2)
    pipeline.schedule_config = {"times": [f"{just_passed:%H:%M}"], "time_zone": "UTC"}
    session.commit()

    SchedulerService(session=session, stale_claim_threshold_seconds=600).tick()

    assert session.scalar(sa.select(sa.func.count()).select_from(PipelineRun)) == 0


def test_a_pipeline_deleted_during_the_pass_does_not_end_it_for_the_others(tmp_path):
    # Each commit expires the pipelines still to come: one deleted meanwhile raised on every
    # attribute, its id in the log line included, and the whole tick was lost.
    from ferryman.db.base import Base
    from ferryman.db.models.tenant import Tenant

    engine = sa.create_engine(f"sqlite:///{tmp_path}/scheduler.db")
    Base.metadata.create_all(engine)
    with sa.orm.Session(engine) as session:
        tenant = Tenant(id=uuid.uuid4(), name="t")
        session.add(tenant)
        session.commit()
        ids = [_make_pipeline(session, tenant, ScheduleType.FIXED_INTERVAL, name).id for name in ("a", "b", "c")]
        svc = SchedulerService(session)
        real = svc._enqueue_if_due
        order = []

        def deleting(pipeline, named):
            if not order:
                order.append(pipeline.id)
                real(pipeline, named)
                with sa.orm.Session(engine) as other:
                    gone = next(i for i in ids if i != pipeline.id and i != ids[-1])
                    other.execute(sa.delete(Pipeline).where(Pipeline.id == gone))
                    other.commit()
                order.append(gone)
                return
            real(pipeline, named)

        with patch.object(svc, "_enqueue_if_due", side_effect=deleting):
            svc._enqueue_due_runs()

        queued = set(session.scalars(sa.select(PipelineRun.pipeline_id)))
    assert queued == set(ids) - {order[1]}


def test_a_pass_reads_the_running_jobs_steps_once(session, tenant):
    for name in ("a", "b", "c"):
        _make_pipeline(session, tenant, ScheduleType.FIXED_INTERVAL, name)
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    with patch("ferryman.jobs.named_by_running", return_value=set()) as read:
        svc._enqueue_due_runs()
    assert read.call_count == 1
    assert len(session.scalars(sa.select(PipelineRun)).all()) == 3
