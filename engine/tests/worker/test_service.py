import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import sqlalchemy as sa

from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.enums import DeleteStrategy, PipelineStatus, ReadStrategy, RunStatus, ScheduleType, WriteMode
from ferryman.worker.service import BatchWorker
from ferryman.worker.signals import ShutdownFlag


class _OneShotFlag:
    # is_set() returns False on the first call, True afterwards: one loop iteration.
    def __init__(self) -> None:
        self._calls = 0

    def is_set(self) -> bool:
        self._calls += 1
        return self._calls > 1

    def set(self) -> None:
        pass


def _seed_queued_run(session, tenant):
    sc = Connection(is_source=True, id=uuid.uuid4(), tenant_id=tenant.id, name="s", connector="fake", config={})
    dc = Connection(is_destination=True, id=uuid.uuid4(), tenant_id=tenant.id, name="d", connector="fake", config={})
    session.add_all([sc, dc])
    session.flush()
    p = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="svc-test",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="tbl",
        read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(p)
    session.flush()
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=p.id,
        status=RunStatus.QUEUED,
        queued_at=datetime.now(timezone.utc),
    )
    session.add(run)
    session.commit()
    return p, run


def test_worker_claims_queued_run(session, tenant):
    pipeline, run = _seed_queued_run(session, tenant)
    flag = ShutdownFlag()

    executor = MagicMock()
    worker = BatchWorker(
        session=session,
        executor=executor,
        worker_id="batch-worker-0",
        poll_interval_seconds=0,
        shutdown_flag=flag,
    )

    flag.set()  # stop after one iteration
    worker.run_once()

    claim = session.scalar(sa.select(RunClaim).where(RunClaim.run_id == run.id))
    assert claim is not None
    assert claim.worker_id == "batch-worker-0"
    executor.execute.assert_called_once()
    assert executor.execute.call_args.args[0] == run.id


def test_a_claim_keeps_the_row_of_the_process_that_made_it(session, tenant):
    # Two workers started with one worker id are told apart by it on the Processes page.
    pipeline, run = _seed_queued_run(session, tenant)
    process_id = uuid.uuid4()
    worker = BatchWorker(session, MagicMock(), "batch-worker-0", 0, ShutdownFlag(), process_id=process_id)

    worker.run_once()

    session.expire_all()
    held = session.get(PipelineRun, run.id)
    assert (held.worker_id, held.process_id) == ("batch-worker-0", process_id)
    # Where the run's wait for a worker ends (the Processes page's queue wait).
    assert held.claimed_at is not None
    session.refresh(run)
    assert run.status == RunStatus.CLAIMED
    assert run.worker_id == "batch-worker-0"


def test_worker_tells_the_executor_which_claim_it_runs_under(session, tenant):
    # So an execution that finds its run already canceled can give up that claim's hold, and no
    # other's.
    pipeline, run = _seed_queued_run(session, tenant)
    executor = MagicMock()
    seen = {}
    executor.execute.side_effect = lambda run_id, token: seen.update(
        token=token, row=session.scalar(sa.select(PipelineRun.claim_token).where(PipelineRun.id == run_id))
    )
    worker = BatchWorker(
        session=session, executor=executor, worker_id="w", poll_interval_seconds=0, shutdown_flag=ShutdownFlag()
    )

    worker.run_once()

    assert seen["token"] is not None
    assert seen["token"] == seen["row"]


def test_each_claim_gets_a_fresh_token(session, tenant):
    # The token, not worker_id (a hostname by default), is what fences a run's writes to the
    # worker that currently owns it.
    pipeline, run = _seed_queued_run(session, tenant)
    worker = BatchWorker(session, MagicMock(), "batch-worker-0", 0, ShutdownFlag())
    worker.run_once()
    session.refresh(run)
    first = run.claim_token
    assert first is not None

    session.execute(sa.delete(RunClaim))
    session.execute(
        sa.update(PipelineRun).where(PipelineRun.id == run.id).values(status=RunStatus.QUEUED, claim_token=None)
    )
    session.commit()
    worker.run_once()
    session.refresh(run)
    assert run.claim_token is not None and run.claim_token != first


def test_worker_run_loop_processes_one_iteration(session, tenant):
    pipeline, run = _seed_queued_run(session, tenant)
    executor = MagicMock()
    worker = BatchWorker(
        session=session,
        executor=executor,
        worker_id="batch-worker-0",
        poll_interval_seconds=0,
        shutdown_flag=_OneShotFlag(),
    )

    worker.run()

    executor.execute.assert_called_once()
    assert executor.execute.call_args.args[0] == run.id
    session.refresh(run)
    assert run.status == RunStatus.CLAIMED


def test_worker_skips_when_no_runs(session, tenant):
    flag = ShutdownFlag()
    executor = MagicMock()
    worker = BatchWorker(
        session=session,
        executor=executor,
        worker_id="batch-worker-0",
        poll_interval_seconds=0,
        shutdown_flag=flag,
    )
    worker.run_once()
    executor.execute.assert_not_called()


def test_worker_does_not_reclaim_terminal_run(session, tenant):
    # A run that already completed (claim row deleted) must not be re-claimable.
    pipeline, run = _seed_queued_run(session, tenant)
    run.status = RunStatus.SUCCEEDED
    session.commit()

    flag = ShutdownFlag()
    worker = BatchWorker(
        session=session,
        executor=MagicMock(),
        worker_id="batch-worker-1",
        poll_interval_seconds=0,
        shutdown_flag=flag,
    )

    claimed = worker._attempt_claim(run.id, run.pipeline_id)

    assert claimed is False
    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED
    assert run.worker_id is None
    assert session.get(RunClaim, run.id) is None


def test_worker_does_not_claim_future_scheduled_run(session, tenant):
    from datetime import timedelta

    pipeline, run = _seed_queued_run(session, tenant)
    # Set scheduled_for to 1 hour in the future
    run.scheduled_for = datetime.now(timezone.utc) + timedelta(hours=1)
    session.commit()

    flag = ShutdownFlag()
    executor = MagicMock()
    worker = BatchWorker(
        session=session,
        executor=executor,
        worker_id="batch-worker-0",
        poll_interval_seconds=0,
        shutdown_flag=flag,
    )
    worker.run_once()
    executor.execute.assert_not_called()


def test_run_loop_survives_a_failing_iteration(session, tenant):
    pipeline, run = _seed_queued_run(session, tenant)
    executor = MagicMock()
    executor.execute.side_effect = RuntimeError("database went away")
    flag = _OneShotFlag()
    flag._calls = -3  # two iterations
    BatchWorker(session, executor, "batch-worker-0", 0, flag).run()
    assert executor.execute.call_count >= 1
    assert flag._calls >= 2, "the loop must keep polling after an iteration fails"


def test_an_idle_worker_leaves_its_sleep_promptly_after_a_stop_request(session):
    # time.sleep(poll_interval) resumes after the signal handler returns, so SIGTERM during
    # an idle poll left the process lingering for the whole interval (and the container
    # runtime may SIGKILL it first).
    import threading
    import time

    flag = ShutdownFlag()
    worker = BatchWorker(
        session=session,
        executor=MagicMock(),
        worker_id="w",
        poll_interval_seconds=5,
        shutdown_flag=flag,
    )
    threading.Timer(0.2, flag.set).start()
    started = time.monotonic()
    worker.run()
    assert time.monotonic() - started < 2.5


def test_each_loop_iteration_marks_progress_even_when_it_fails(session):
    # Liveness hears from this loop while the worker is idle. A failed iteration (the
    # database is down) still counts: restarting the worker would not bring it back.
    from ferryman.ops import Progress

    progress = MagicMock(spec=Progress)
    worker = BatchWorker(
        session=session,
        executor=MagicMock(),
        worker_id="batch-worker-0",
        poll_interval_seconds=0,
        shutdown_flag=_OneShotFlag(),
        progress=progress,
    )
    with (
        patch.object(worker, "run_once", side_effect=RuntimeError("database is down")),
        patch("ferryman.worker.service.log"),
    ):
        worker.run()
    progress.beat.assert_called_once()


def test_the_busy_gauge_is_one_while_a_run_executes_and_zero_after(session, tenant):
    from prometheus_client import REGISTRY

    _seed_queued_run(session, tenant)
    seen = []
    executor = MagicMock()
    executor.execute.side_effect = lambda run_id, token: seen.append(REGISTRY.get_sample_value("ferryman_worker_busy"))
    worker = BatchWorker(
        session=session,
        executor=executor,
        worker_id="batch-worker-0",
        poll_interval_seconds=0,
        shutdown_flag=ShutdownFlag(),
    )
    worker.run_once()
    assert seen == [1.0]
    assert REGISTRY.get_sample_value("ferryman_worker_busy") == 0.0


def test_a_failed_loop_iteration_is_counted(session):
    from prometheus_client import REGISTRY

    before = REGISTRY.get_sample_value("ferryman_worker_loop_errors_total") or 0
    worker = BatchWorker(
        session=session,
        executor=MagicMock(),
        worker_id="batch-worker-0",
        poll_interval_seconds=0,
        shutdown_flag=_OneShotFlag(),
    )
    with (
        patch.object(worker, "run_once", side_effect=RuntimeError("database is down")),
        patch("ferryman.worker.service.log"),
    ):
        worker.run()
    assert REGISTRY.get_sample_value("ferryman_worker_loop_errors_total") == before + 1


def _worker(session):
    return BatchWorker(
        session=session,
        executor=MagicMock(),
        worker_id="batch-worker-0",
        poll_interval_seconds=0,
        shutdown_flag=ShutdownFlag(),
    )


def _limited_connection(session, tenant, limit, both=False):
    c = Connection(
        is_source=True,
        is_destination=both,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"c-{uuid.uuid4().hex[:8]}",
        connector="fake",
        config={},
        max_concurrent_runs=limit,
    )
    session.add(c)
    session.flush()
    return c


def _run_on(session, tenant, source, destination, status=RunStatus.QUEUED, age=0):
    p = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"p-{uuid.uuid4().hex[:8]}",
        source_config_id=source.id,
        destination_config_id=destination.id,
        stream="tbl",
        read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(p)
    session.flush()
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=p.id,
        status=status,
        queued_at=datetime.now(timezone.utc) - timedelta(seconds=age),
    )
    session.add(run)
    session.commit()
    return run


def _status(session, run):
    session.expire_all()
    return session.get(PipelineRun, run.id).status


def test_worker_passes_over_a_run_whose_connection_is_full(session, tenant, source_config, dest_config):
    full = _limited_connection(session, tenant, 1)
    _run_on(session, tenant, full, dest_config, RunStatus.RUNNING)
    older = _run_on(session, tenant, full, dest_config, age=60)
    newer = _run_on(session, tenant, source_config, dest_config, age=5)

    assert _worker(session)._try_claim_next_run() == newer.id
    assert _status(session, older) == RunStatus.QUEUED


def test_worker_claims_up_to_the_limit_and_no_further(session, tenant, dest_config):
    source = _limited_connection(session, tenant, 2)
    runs = [_run_on(session, tenant, source, dest_config, age=age) for age in (30, 20, 10)]
    worker = _worker(session)

    claimed = [worker._try_claim_next_run() for _ in range(3)]

    assert claimed == [runs[0].id, runs[1].id, None]
    assert _status(session, runs[2]) == RunStatus.QUEUED


def test_worker_takes_the_oldest_run_that_may_start(session, tenant, source_config, dest_config):
    full = _limited_connection(session, tenant, 1)
    _run_on(session, tenant, full, dest_config, RunStatus.RUNNING)
    _run_on(session, tenant, full, dest_config, age=90)
    _run_on(session, tenant, source_config, dest_config, age=10)
    oldest_free = _run_on(session, tenant, source_config, dest_config, age=50)

    assert _worker(session)._try_claim_next_run() == oldest_free.id


def test_a_run_needing_two_limited_connections_waits_for_both(session, tenant, source_config, dest_config):
    source = _limited_connection(session, tenant, 1)
    destination = _limited_connection(session, tenant, 1, both=True)
    on_source = _run_on(session, tenant, source, dest_config, RunStatus.RUNNING)
    waiting = _run_on(session, tenant, source, destination)
    worker = _worker(session)

    assert worker._try_claim_next_run() is None

    session.execute(sa.update(PipelineRun).where(PipelineRun.id == on_source.id).values(status=RunStatus.SUCCEEDED))
    session.commit()
    assert worker._try_claim_next_run() == waiting.id


def test_lowering_a_limit_cancels_nothing(session, tenant, dest_config):
    source = _limited_connection(session, tenant, 2)
    running = [_run_on(session, tenant, source, dest_config, RunStatus.RUNNING) for _ in range(2)]
    third = _run_on(session, tenant, source, dest_config)

    source.max_concurrent_runs = 1
    session.commit()

    assert _worker(session)._try_claim_next_run() is None
    assert [_status(session, r) for r in running] == [RunStatus.RUNNING, RunStatus.RUNNING]
    assert _status(session, third) == RunStatus.QUEUED


def test_the_claim_refuses_a_run_whose_connection_filled_since_the_candidates_were_read(session, tenant, dest_config):
    source = _limited_connection(session, tenant, 1)
    _run_on(session, tenant, source, dest_config, RunStatus.RUNNING)
    late = _run_on(session, tenant, source, dest_config)

    assert _worker(session)._attempt_claim(late.id, late.pipeline_id) is False
    assert _status(session, late) == RunStatus.QUEUED
    assert session.scalar(sa.select(RunClaim).where(RunClaim.run_id == late.id)) is None


def test_worker_leaves_a_canceled_runs_place_until_its_worker_has_let_go(session, tenant, dest_config):
    # Canceled while a worker held it: that worker still has the connection open (#478).
    source = _limited_connection(session, tenant, 1)
    canceled = _run_on(session, tenant, source, dest_config, RunStatus.CANCELED)
    canceled.releasing_until = datetime.now(timezone.utc) + timedelta(minutes=10)
    session.commit()
    waiting = _run_on(session, tenant, source, dest_config)
    worker = _worker(session)

    assert worker._try_claim_next_run() is None
    assert worker._attempt_claim(waiting.id, waiting.pipeline_id) is False

    session.execute(sa.update(PipelineRun).where(PipelineRun.id == canceled.id).values(releasing_until=None))
    session.commit()
    assert worker._try_claim_next_run() == waiting.id


def test_a_run_canceled_between_its_claim_and_its_start_gives_its_place_up_at_once(session, tenant, dest_config):
    # The whole path, worker to executor: the claim commits, a cancel lands before the executor
    # reads the row, and the hold it set must not stand for the stale threshold with nothing open
    # (Copilot's review of #480).
    from types import SimpleNamespace

    from ferryman.api.runs import cancel_run
    from ferryman.worker.executor import RunExecutor

    source = _limited_connection(session, tenant, 1)
    first = _run_on(session, tenant, source, dest_config, age=30)
    second = _run_on(session, tenant, source, dest_config, age=10)
    registry = MagicMock()
    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0")
    worker = BatchWorker(
        session=session,
        executor=executor,
        worker_id="batch-worker-0",
        poll_interval_seconds=0,
        shutdown_flag=ShutdownFlag(),
    )
    claim = worker._try_claim_next_run

    def claim_then_cancel():
        run_id = claim()
        if run_id == first.id:
            cancel_run(session, tenant.id, run_id, SimpleNamespace(label="ops@x.com"))
            held = session.get(PipelineRun, run_id)
            assert held.releasing_until is not None and held.releasing_token is not None
        return run_id

    worker._try_claim_next_run = claim_then_cancel

    worker.run_once()

    registry.get_source.assert_not_called()
    session.expire_all()
    canceled = session.get(PipelineRun, first.id)
    assert (canceled.status, canceled.releasing_until, canceled.releasing_token) == (RunStatus.CANCELED, None, None)
    # And the place is the next run's at the very next poll.
    assert claim() == second.id


def _held_connection(session, tenant, status, both=False):
    from ferryman.enums import ConnectionStatus

    c = _limited_connection(session, tenant, None, both=both)
    c.status = ConnectionStatus(status)
    session.commit()
    return c


def test_worker_leaves_a_run_whose_connection_is_paused_and_takes_the_next(session, tenant, source_config, dest_config):
    # Queued, not canceled: it starts when the connection is resumed (#484).
    paused = _held_connection(session, tenant, "PAUSED")
    held = _run_on(session, tenant, paused, dest_config, age=60)
    free = _run_on(session, tenant, source_config, dest_config, age=5)
    worker = _worker(session)

    assert worker._try_claim_next_run() == free.id
    assert worker._try_claim_next_run() is None
    assert _status(session, held) == RunStatus.QUEUED


def test_worker_leaves_a_run_whose_destination_is_disabled(session, tenant, source_config):
    disabled = _held_connection(session, tenant, "DISABLED", both=True)
    held = _run_on(session, tenant, source_config, disabled)

    assert _worker(session)._try_claim_next_run() is None
    assert _status(session, held) == RunStatus.QUEUED


def test_the_claim_itself_refuses_a_run_whose_connection_is_held(session, tenant, dest_config):
    # The candidates were read before the pause committed.
    paused = _held_connection(session, tenant, "PAUSED")
    held = _run_on(session, tenant, paused, dest_config)

    assert _worker(session)._attempt_claim(held.id, held.pipeline_id) is False
    assert _status(session, held) == RunStatus.QUEUED
    assert session.scalar(sa.select(RunClaim).where(RunClaim.run_id == held.id)) is None


def test_worker_takes_a_held_run_once_its_connection_is_active_again(session, tenant, dest_config):
    from ferryman.enums import ConnectionStatus

    paused = _held_connection(session, tenant, "PAUSED")
    held = _run_on(session, tenant, paused, dest_config)
    worker = _worker(session)
    assert worker._try_claim_next_run() is None

    paused.status = ConnectionStatus.ACTIVE
    session.commit()

    assert worker._try_claim_next_run() == held.id
