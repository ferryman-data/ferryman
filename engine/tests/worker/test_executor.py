import dataclasses
import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from unittest.mock import MagicMock

import pyarrow as pa
import pytest
import sqlalchemy as sa

from ferryman.connectors.base import ChangeRead, IncrementalRead, SchemaChanges, SourceSchema, WriteResult
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.pipeline_slot import PipelineSlot
from ferryman.db.models.run_claim import RunClaim
from ferryman.db.models.schema_change import SchemaChangeEvent
from ferryman.enums import (
    DeleteStrategy,
    Operation,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    TypeChangePolicy,
    WriteMode,
)
from ferryman.errors import CloudError
from ferryman.records import Batch, Record
from ferryman.worker.executor import RunExecutor, _by_batches, staging_table_name
from tests.worker.conftest import fake_destination, fake_registry


def _make_full_pipeline(session, tenant):
    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="src",
        connector="fake",
        config={"host": "localhost"},
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="dst",
        connector="fake",
        config={"host": "localhost"},
    )
    session.add_all([sc, dc])
    session.flush()

    p = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="exec-test",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="users",
        read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.SOFT_DELETE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(p)
    session.flush()

    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=p.id,
        status=RunStatus.CLAIMED,
        queued_at=datetime.now(timezone.utc),
        worker_id="batch-worker-0",
        claim_token=uuid.uuid4(),
    )
    session.add(run)
    session.commit()

    claim = RunClaim(run_id=run.id, worker_id="batch-worker-0")
    session.add(claim)
    session.commit()
    return p, run, sc, dc


def _make_incremental_pipeline(session, tenant, write_mode=WriteMode.MERGE, read_config=None):
    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="isrc",
        connector="fake",
        config={"host": "localhost"},
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="idst",
        connector="fake",
        config={"host": "localhost"},
    )
    session.add_all([sc, dc])
    session.flush()
    p = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="inc-test",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="users",
        read_strategy=ReadStrategy.INCREMENTAL,
        primary_key_columns=["id"],
        write_mode=write_mode,
        delete_strategy=DeleteStrategy.IGNORE,
        read_config={"cursor_column": "updated_at"} if read_config is None else read_config,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(p)
    session.flush()
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=p.id,
        status=RunStatus.CLAIMED,
        queued_at=datetime.now(timezone.utc),
        worker_id="batch-worker-0",
        claim_token=uuid.uuid4(),
    )
    session.add(run)
    session.commit()
    session.add(RunClaim(run_id=run.id, worker_id="batch-worker-0"))
    session.commit()
    return p, run, sc, dc


def _ts_rec(rid, name, ts):
    return Record(
        stream="users",
        data={"id": rid, "name": name, "updated_at": ts},
        extracted_at=datetime.now(timezone.utc),
    )


def _inc_registry(records, write_result=None):
    fake_src = MagicMock()
    fake_src.reads_in_parts = False
    fake_src.declares_keys = False
    fake_src.part_problem.return_value = None
    fake_src.discovery_checkpoint.return_value = None
    fake_src.supported_strategies = [ReadStrategy.FULL_LOAD, ReadStrategy.INCREMENTAL]
    fake_src.discover.return_value = SourceSchema(
        stream="users",
        columns={"id": "integer", "name": "text", "updated_at": "timestamptz", "created_at": "timestamptz"},
    )
    if isinstance(records, Exception):
        fake_src.extract.side_effect = records
    else:
        fake_src.extract.return_value = iter(records)
    fake_dst = fake_destination(written=write_result or WriteResult(0, 0))
    registry = fake_registry(fake_src, fake_dst)
    return registry, fake_src, fake_dst


def _make_fake_source(records=None):
    src = MagicMock()
    src.supported_strategies = [ReadStrategy.FULL_LOAD, ReadStrategy.INCREMENTAL]
    src.discover.return_value = SourceSchema(stream="users", columns={"id": "integer", "name": "varchar"})
    src.replica_identity_columns.return_value = None
    src.extracted_full_snapshot.return_value = False
    src.discovery_checkpoint.return_value = None
    src.reads_in_parts = False
    src.declares_keys = False
    src.part_problem.return_value = None
    src.extract.return_value = iter(
        records
        or [
            Record(
                stream="users",
                data={"id": 1, "name": "Alice"},
                extracted_at=datetime.now(timezone.utc),
            ),
        ]
    )
    return src


def _run_to_success(session, tenant, mocker, fake_src=None, fake_dst=None):
    log = mocker.patch("ferryman.worker.executor.log")
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    registry = fake_registry(
        fake_src or _make_fake_source(),
        fake_dst or fake_destination(written=WriteResult(records_written=1, records_skipped=0)),
    )
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100).execute(run.id)
    session.refresh(run)
    return run, [c.args[0] for c in log.warning.call_args_list]


def test_connector_close_failures_after_a_run_are_logged(session, tenant, mocker):
    # They were swallowed with `pass`: a destination that failed to release its advisory
    # lock left no trace, so the next run's "could not get the lock" couldn't be traced.
    src = _make_fake_source()
    src.close.side_effect = RuntimeError("source close failed")
    dst = fake_destination(written=WriteResult(records_written=1, records_skipped=0))
    dst.close.side_effect = RuntimeError("destination close failed")
    run, warnings = _run_to_success(session, tenant, mocker, src, dst)
    assert run.status == RunStatus.SUCCEEDED
    assert any("source" in w for w in warnings)
    assert any("destination" in w for w in warnings)


def test_a_successful_run_drops_its_staging_table(session, tenant, mocker):
    # Nothing dropped it after the merge: a pipeline alone in its schema kept a second copy
    # of its last load (1.4 GB beside a 1.5 GB table at 5M rows) until something else ran.
    dst = fake_destination(written=WriteResult(records_written=1, records_skipped=0))
    run, _ = _run_to_success(session, tenant, mocker, fake_dst=dst)
    assert run.status == RunStatus.SUCCEEDED
    dst.drop_staging_table.assert_called_once_with(staging_table_name(run.pipeline_id))


def test_a_failed_run_keeps_its_staging_table(session, tenant, mocker):
    dst = fake_destination()
    dst.merge_to_final.side_effect = RuntimeError("merge failed")
    run, _ = _run_to_success(session, tenant, mocker, fake_dst=dst)
    assert run.status == RunStatus.FAILED
    dst.drop_staging_table.assert_not_called()


def test_a_staging_table_that_cannot_be_dropped_leaves_the_run_succeeded(session, tenant, mocker):
    dst = fake_destination(written=WriteResult(records_written=1, records_skipped=0))
    dst.drop_staging_table.side_effect = RuntimeError("canceling statement due to lock timeout")
    run, warnings = _run_to_success(session, tenant, mocker, fake_dst=dst)
    assert run.status == RunStatus.SUCCEEDED
    assert any("clean up" in w for w in warnings)


def test_a_claim_that_cannot_be_released_is_logged(session, tenant, mocker):
    # The run is SUCCEEDED but its claim row lingers until the sweeper; that must be visible.
    mocker.patch.object(RunExecutor, "_delete_claim", side_effect=RuntimeError("db down"))
    run, warnings = _run_to_success(session, tenant, mocker)
    assert run.status == RunStatus.SUCCEEDED
    assert any("claim" in w for w in warnings)


def test_a_run_for_a_disabled_pipeline_is_canceled_without_touching_anything(session, tenant):
    # DISABLED is a hard stop and delete relies on it ("close the door first"), but the worker
    # never looked at the pipeline's status: a run queued before the disable still executed
    # and recreated the staging and final tables.
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    pipeline.status = PipelineStatus.DISABLED
    session.commit()
    registry = MagicMock()

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.CANCELED
    assert "disabled" in run.error_message.lower()
    assert run.completed_at is not None
    registry.get_source.assert_not_called()
    registry.get_destination.assert_not_called()
    assert session.get(RunClaim, run.id) is None


def test_a_run_for_a_paused_pipeline_still_executes(session, tenant):
    # Paused stops the schedule only; a manual run is allowed (api/runs.py:trigger_run).
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    pipeline.status = PipelineStatus.PAUSED
    session.commit()
    registry = fake_registry(
        _make_fake_source(), fake_destination(written=WriteResult(records_written=1, records_skipped=0))
    )

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED


def test_a_run_the_scheduler_queued_for_a_paused_pipeline_is_canceled(session, tenant):
    # #127: a pause cancels what the scheduler queued, but a scheduler that read the pipeline
    # before the pause committed can still insert one after it (Copilot's review of #170). The run
    # above (a manual one, scheduled_for NULL) still executes.
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    pipeline.status = PipelineStatus.PAUSED
    run.scheduled_for = datetime.now(timezone.utc)
    session.commit()
    registry = MagicMock()

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)

    session.refresh(run)
    assert (run.status, run.error_message) == (RunStatus.CANCELED, "The pipeline was paused before this run started.")
    registry.get_source.assert_not_called()
    assert session.get(RunClaim, run.id) is None


def test_a_job_runs_step_claimed_for_a_paused_pipeline_is_canceled_as_owed(session, tenant):
    # It has no slot, but a paused pipeline holds its step: canceled with the cause its job run
    # reads, which queues it again on a resume (jobs.owed).
    from ferryman import jobs
    from ferryman.db.models.job import Job, JobStep
    from ferryman.enums import CancelCause, JobStatus, JobStepKind, ScheduleType

    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    job = Job(
        id=uuid.uuid4(), tenant_id=tenant.id, name="nightly", schedule_type=ScheduleType.MANUAL, status=JobStatus.ACTIVE
    )
    session.add(job)
    session.flush()
    session.add(JobStep(job_id=job.id, position=0, kind=JobStepKind.PIPELINE, pipeline_id=pipeline.id))
    session.commit()
    run.job_run_id = jobs.queue_run(session, job)
    pipeline.status = PipelineStatus.PAUSED
    session.commit()
    registry = MagicMock()

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)

    session.refresh(run)
    assert (run.status, run.cancel_cause) == (RunStatus.CANCELED, CancelCause.PAUSE)
    registry.get_source.assert_not_called()


def test_shutdown_is_noticed_between_records_not_only_when_a_batch_fills(session, tenant):
    # The shutdown and lost-claim checks ran only once `batch_size` records had arrived, so a
    # source that trickles rows kept the run going long after a stop was requested.
    from ferryman.worker.signals import ShutdownFlag

    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    flag = ShutdownFlag()
    pulled = []

    def records():
        for i in range(1, 6):
            pulled.append(i)
            if i == 1:
                flag.set()
            yield Record(stream="users", data={"id": i}, extracted_at=datetime.now(timezone.utc))

    src = _make_fake_source()
    src.extract.return_value = records()
    registry = fake_registry(src)

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=1000, shutdown=flag).execute(
        run.id
    )

    session.refresh(run)
    assert pulled == [1], "stopped at the first record after the flag, not after a full batch"
    assert run.status == RunStatus.QUEUED


def test_a_succeeded_run_records_what_the_merge_inserted_updated_and_deleted(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    registry = fake_registry(
        _make_fake_source(),
        fake_destination(
            written=WriteResult(
                records_written=5,
                records_skipped=0,
                records_inserted=3,
                records_updated=2,
                records_deleted=4,
            )
        ),
    )

    RunExecutor(session=session, registry=registry, worker_id="w", batch_size=100).execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED
    assert (run.records_inserted, run.records_updated, run.records_deleted) == (3, 2, 4)


def test_a_destination_that_cannot_split_its_writes_leaves_the_counts_unknown(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    registry = fake_registry(
        _make_fake_source(), fake_destination(written=WriteResult(records_written=1, records_skipped=0))
    )

    RunExecutor(session=session, registry=registry, worker_id="w", batch_size=100).execute(run.id)

    session.refresh(run)
    assert run.records_written == 1
    assert (run.records_inserted, run.records_updated, run.records_deleted) == (None, None, None)


def test_executor_succeeds(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)

    fake_src = _make_fake_source()
    fake_dst = fake_destination(written=WriteResult(records_written=1, records_skipped=0))

    registry = fake_registry(fake_src, fake_dst)

    executor = RunExecutor(
        session=session,
        registry=registry,
        worker_id="batch-worker-0",
        batch_size=100,
    )
    executor.execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED
    assert run.records_extracted == 1
    assert run.records_written == 1
    assert run.completed_at is not None

    claim = session.scalar(sa.select(RunClaim).where(RunClaim.run_id == run.id))
    assert claim is None


def test_executor_fails_on_source_error(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)

    fake_src = MagicMock()
    fake_src.reads_in_parts = False
    fake_src.declares_keys = False
    fake_src.part_problem.return_value = None
    fake_src.discovery_checkpoint.return_value = None
    fake_src.supported_strategies = [ReadStrategy.FULL_LOAD, ReadStrategy.INCREMENTAL]
    fake_src.discover.return_value = SourceSchema(stream="users", columns={"id": "integer"})
    fake_src.extract.side_effect = RuntimeError("connection refused")

    registry = fake_registry(fake_src)

    executor = RunExecutor(
        session=session,
        registry=registry,
        worker_id="batch-worker-0",
        batch_size=100,
    )
    executor.execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.FAILED
    assert "connection refused" in run.error_message
    assert run.completed_at is not None

    claim = session.scalar(sa.select(RunClaim).where(RunClaim.run_id == run.id))
    assert claim is None


def test_staging_table_name_is_deterministic_and_dash_free():
    pid = uuid.UUID("12345678-1234-1234-1234-1234567890ab")
    name = staging_table_name(pid)
    assert name == "_dr_staging_123456781234123412341234567890ab"
    assert "-" not in name
    assert staging_table_name(str(pid)) == name


def _take_over(session, run_id, worker_id="worker-B"):
    # What the stale-claim sweep plus another worker's claim do to a run.
    token = uuid.uuid4()
    session.execute(sa.delete(RunClaim).where(RunClaim.run_id == run_id))
    session.execute(
        sa.update(PipelineRun)
        .where(PipelineRun.id == run_id)
        .values(status=RunStatus.CLAIMED, worker_id=worker_id, claim_token=token)
    )
    session.execute(
        sa.insert(RunClaim).values(
            run_id=run_id,
            worker_id=worker_id,
            claimed_at=datetime.now(timezone.utc),
        )
    )
    session.commit()
    return token


def test_executor_writes_nothing_once_its_claim_is_taken_over(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    fake_dst = fake_destination()
    fake_dst.merge_to_final.side_effect = lambda **kw: (_take_over(session, run.id), WriteResult(1, 0))[1]
    registry = fake_registry(_make_fake_source(), fake_dst)

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)

    session.expire_all()
    run = session.get(PipelineRun, run.id)
    assert run.status == RunStatus.CLAIMED, "must not overwrite the new owner's status"
    assert run.worker_id == "worker-B"
    claim = session.get(RunClaim, run.id)
    assert claim is not None and claim.worker_id == "worker-B", "must not delete the new owner's claim"


def test_executor_failure_after_takeover_writes_nothing(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)

    def merge(**kw):
        _take_over(session, run.id)
        raise RuntimeError("merge blew up")

    fake_dst = fake_destination()
    fake_dst.merge_to_final.side_effect = merge
    registry = fake_registry(_make_fake_source(), fake_dst)

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)

    session.expire_all()
    run = session.get(PipelineRun, run.id)
    assert run.status == RunStatus.CLAIMED
    assert run.error_message is None
    assert session.get(RunClaim, run.id).worker_id == "worker-B"


def test_executor_stops_before_merge_when_claim_lost_during_extraction(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    fake_dst = fake_destination(written=WriteResult(1, 0))
    fake_dst.write_staging.side_effect = lambda *a: _take_over(session, run.id)
    registry = fake_registry(_make_fake_source(), fake_dst)

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)

    fake_dst.merge_to_final.assert_not_called()
    fake_dst.close.assert_called_once()
    session.expire_all()
    run = session.get(PipelineRun, run.id)
    assert run.status == RunStatus.CLAIMED
    assert run.error_message is None
    assert session.get(RunClaim, run.id).worker_id == "worker-B"


def test_executor_stops_without_writing_when_its_run_is_canceled(session, tenant):
    # A cancel revokes the claim token; the executor's next fenced write fails, so it stops
    # before the merge and leaves the CANCELED status alone.
    from types import SimpleNamespace

    from ferryman.api.runs import cancel_run

    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    run.claim_token = uuid.uuid4()  # as the worker's claim sets it
    session.commit()
    fake_dst = fake_destination(written=WriteResult(1, 0))
    fake_dst.write_staging.side_effect = lambda *a: cancel_run(
        session, tenant.id, run.id, SimpleNamespace(label="ops@x.com")
    )
    registry = fake_registry(_make_fake_source(), fake_dst)

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)

    fake_dst.merge_to_final.assert_not_called()
    session.expire_all()
    assert session.get(PipelineRun, run.id).status == RunStatus.CANCELED


def _canceled_mid_write(session, tenant, close_error=None, **executor):
    # A run canceled, as the API cancels, while the executor is writing its staged rows; with what
    # the run's hold on its place read as each connector was closed.
    from types import SimpleNamespace

    from ferryman.api.runs import cancel_run

    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    run.claim_token = uuid.uuid4()
    session.commit()
    seen: dict = {}

    def hold():
        return session.scalar(sa.select(PipelineRun.releasing_until).where(PipelineRun.id == run.id))

    fake_src = _make_fake_source()
    fake_src.close.side_effect = lambda: seen.setdefault("source", hold())
    fake_dst = fake_destination(written=WriteResult(1, 0))
    fake_dst.write_staging.side_effect = lambda *a: cancel_run(
        session, tenant.id, run.id, SimpleNamespace(label="ops@x.com")
    )
    fake_dst.close.side_effect = lambda: seen.setdefault("destination", hold())
    if close_error is not None:
        fake_dst.close.side_effect = close_error
    registry = fake_registry(fake_src, fake_dst)
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", **executor).execute(run.id)
    session.expire_all()
    return session.get(PipelineRun, run.id), seen


def test_a_canceled_run_lets_go_of_its_place_once_its_connectors_are_closed(session, tenant):
    # The cancel kept its place under its connections' limits; only the worker knows when the
    # database is let go of (#478).
    run, seen = _canceled_mid_write(session, tenant)

    assert run.status == RunStatus.CANCELED
    assert seen["source"] is not None and seen["destination"] is not None, "let go before a connector was closed"
    assert run.releasing_until is None


def test_a_hold_stays_when_a_connector_could_not_be_closed(session, tenant, mocker):
    # A close that raised may have left the session open: the place is not given up on a guess.
    mocker.patch("ferryman.worker.executor.log")
    run, _ = _canceled_mid_write(session, tenant, close_error=RuntimeError("spool cleanup failed"))

    assert run.status == RunStatus.CANCELED
    assert run.releasing_until is not None


def test_a_teardown_leaves_another_claims_hold(session, tenant):
    # This execution's run was taken back and claimed again by another worker, which was then
    # canceled: that hold is the other worker's to give up, its connectors still open.
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    run.claim_token = uuid.uuid4()
    session.commit()
    others = uuid.uuid4()
    until = datetime.now(timezone.utc) + timedelta(minutes=5)

    def taken_over_then_canceled(*a):
        session.execute(
            sa.update(PipelineRun)
            .where(PipelineRun.id == run.id)
            .values(status=RunStatus.CANCELED, claim_token=None, releasing_until=until, releasing_token=others)
        )
        session.commit()

    fake_dst = fake_destination(written=WriteResult(1, 0))
    fake_dst.write_staging.side_effect = taken_over_then_canceled
    registry = fake_registry(_make_fake_source(), fake_dst)

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)

    session.expire_all()
    left = session.get(PipelineRun, run.id)
    assert left.releasing_until is not None
    assert left.releasing_token == others


def test_a_run_canceled_just_before_a_connector_fails_still_lets_go(session, tenant, mocker):
    # The failure is what the executor sees; recording it finds the claim revoked. The place was
    # then held for the whole stale threshold with nothing open.
    from types import SimpleNamespace

    from ferryman.api.runs import cancel_run

    mocker.patch("ferryman.worker.executor.log")
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    run.claim_token = uuid.uuid4()
    session.commit()

    def cancel_then_fail(*a):
        cancel_run(session, tenant.id, run.id, SimpleNamespace(label="ops@x.com"))
        raise RuntimeError("connection reset")

    fake_dst = fake_destination(written=WriteResult(1, 0))
    fake_dst.write_staging.side_effect = cancel_then_fail
    registry = fake_registry(_make_fake_source(), fake_dst)

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)

    session.expire_all()
    left = session.get(PipelineRun, run.id)
    assert left.status == RunStatus.CANCELED
    assert left.releasing_until is None


def test_an_execution_whose_claim_was_taken_over_opens_nothing(session, tenant):
    # This worker claimed the run, stalled, and the sweep gave it to another: the row's token is
    # the other's. Run under it, this execution would fence its writes on, and later give up the
    # hold of, a claim that is not its own (Copilot's review of #480).
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    others = uuid.uuid4()
    run.claim_token = others
    session.commit()
    registry = MagicMock()

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id, uuid.uuid4())

    registry.get_source.assert_not_called()
    registry.get_destination.assert_not_called()
    session.expire_all()
    left = session.get(PipelineRun, run.id)
    assert (left.status, left.claim_token) == (RunStatus.CLAIMED, others)


def test_a_run_canceled_as_its_worker_stops_still_lets_go(session, tenant, mocker):
    # The stop is what the executor acts on; handing the run back finds the claim revoked and
    # changes nothing. The hold then stayed for the whole stale threshold with nothing open.
    from types import SimpleNamespace

    from ferryman.api.runs import cancel_run
    from ferryman.worker.signals import ShutdownFlag

    mocker.patch("ferryman.worker.executor.log")
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    run.claim_token = uuid.uuid4()
    session.commit()
    stopping = ShutdownFlag()

    def rows(*a):
        # Before the first record reaches the loop, whose stop check comes ahead of any write.
        cancel_run(session, tenant.id, run.id, SimpleNamespace(label="ops@x.com"))
        stopping.set()
        yield Record(stream="users", data={"id": 1, "name": "Alice"}, extracted_at=datetime.now(timezone.utc))

    fake_src = _make_fake_source()
    fake_src.extract.side_effect = rows
    fake_dst = fake_destination(written=WriteResult(1, 0))
    registry = fake_registry(fake_src, fake_dst)

    handed_back = _metric("ferryman_runs_finished_total", outcome="handed_back")
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", shutdown=stopping).execute(run.id)

    assert _metric("ferryman_runs_finished_total", outcome="handed_back") == handed_back + 1
    fake_dst.merge_to_final.assert_not_called()
    session.expire_all()
    left = session.get(PipelineRun, run.id)
    assert left.status == RunStatus.CANCELED
    assert left.releasing_until is None


def _canceled_before_it_started(session, tenant):
    # Claimed, then canceled before the executor read it: no connector was ever opened.
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    token = uuid.uuid4()
    session.execute(
        sa.update(PipelineRun)
        .where(PipelineRun.id == run.id)
        .values(
            status=RunStatus.CANCELED,
            claim_token=None,
            releasing_until=datetime.now(timezone.utc) + timedelta(minutes=10),
            releasing_token=token,
        )
    )
    session.commit()
    registry = MagicMock()
    return run, token, RunExecutor(session=session, registry=registry, worker_id="batch-worker-0"), registry


def test_a_run_canceled_before_it_started_lets_go_at_once(session, tenant):
    run, token, executor, registry = _canceled_before_it_started(session, tenant)

    executor.execute(run.id, token)

    registry.get_source.assert_not_called()
    session.expire_all()
    assert session.get(PipelineRun, run.id).releasing_until is None


def test_a_run_canceled_before_it_started_keeps_a_hold_that_is_not_this_claims(session, tenant):
    run, token, executor, _ = _canceled_before_it_started(session, tenant)

    executor.execute(run.id, uuid.uuid4())
    executor.execute(run.id)

    session.expire_all()
    assert session.get(PipelineRun, run.id).releasing_until is not None


def test_a_hold_that_cannot_be_cleared_is_logged_and_left_to_run_out(session, tenant, mocker):
    log = mocker.patch("ferryman.worker.executor.log")
    mocker.patch.object(RunExecutor, "_let_go", side_effect=sa.exc.OperationalError("x", {}, Exception("down")))

    run, _ = _canceled_mid_write(session, tenant)

    assert run.status == RunStatus.CANCELED
    assert run.releasing_until is not None
    assert any("could not give up" in str(c.args[0]) for c in log.warning.call_args_list)


def test_a_run_that_ends_by_itself_has_no_hold_to_let_go_of(session, tenant, mocker):
    let_go = mocker.spy(RunExecutor, "_let_go")
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    registry = fake_registry(_make_fake_source(), fake_destination(written=WriteResult(1, 0)))

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)

    session.expire_all()
    assert session.get(PipelineRun, run.id).status == RunStatus.SUCCEEDED
    let_go.assert_not_called()


def test_a_failing_cleanup_does_not_fail_the_run(session, tenant):
    # Staging/slot cleanup is housekeeping for other pipelines; a DROP that fails (another
    # owner) or a slot listing that errors must not fail this run.
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    fake_dst = fake_destination(written=WriteResult(1, 0))
    fake_dst.cleanup_stale_staging_tables.side_effect = RuntimeError("must be owner of table")
    fake_src = _make_fake_source()
    fake_src.drop_slots.side_effect = RuntimeError("permission denied")
    registry = fake_registry(fake_src, fake_dst)

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED, run.error_message


def test_an_edit_landing_mid_run_does_not_change_how_the_run_applies(session, tenant):
    # L-04: every commit expired the pipeline, so its config was re-read mid-run; an edit
    # landing between the API's unlocked active-run check and its commit could stage a run
    # under FULL_LOAD and apply it as CDC.
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)

    def edit(*_):
        session.execute(
            sa.update(Pipeline)
            .where(Pipeline.id == pipeline.id)
            .values(
                read_strategy=ReadStrategy.CDC,
                delete_strategy=DeleteStrategy.HARD_DELETE,
                primary_key_columns=["other"],
            )
        )
        session.commit()

    fake_dst = fake_destination(written=WriteResult(1, 0))
    fake_dst.write_staging.side_effect = edit
    registry = fake_registry(_make_fake_source(), fake_dst)

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)

    fake_dst.apply_changes.assert_not_called()
    kwargs = fake_dst.merge_to_final.call_args.kwargs
    assert (kwargs["primary_key_columns"], kwargs["delete_strategy"]) == (
        ["id"],
        DeleteStrategy.SOFT_DELETE,
    )
    session.expire_all()
    assert session.get(PipelineRun, run.id).status == RunStatus.SUCCEEDED


def _stopping(flag):
    def write(*_):
        flag.set()

    return write


def test_shutdown_during_extraction_hands_the_run_back(session, tenant):
    # L-03: SIGTERM only stopped the loop after the run; Docker's kill then left the run
    # active with its claim for the stale threshold, blocking the pipeline, and since M-18
    # the reclaim also spent an attempt. A graceful stop now re-queues it untouched.
    from ferryman.worker.signals import ShutdownFlag

    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    run.claim_token = uuid.uuid4()
    session.commit()
    flag = ShutdownFlag()
    records = [Record(stream="users", data={"id": i}, extracted_at=datetime.now(timezone.utc)) for i in (1, 2)]
    fake_dst = fake_destination(written=WriteResult(2, 0))
    fake_dst.write_staging.side_effect = _stopping(flag)
    registry = fake_registry(_make_fake_source(records=records), fake_dst)

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=1, shutdown=flag).execute(
        run.id
    )

    fake_dst.merge_to_final.assert_not_called()
    fake_dst.close.assert_called_once()
    session.expire_all()
    run = session.get(PipelineRun, run.id)
    assert (run.status, run.attempt, run.claim_token, run.worker_id) == (RunStatus.QUEUED, 1, None, None)
    assert session.get(RunClaim, run.id) is None


def test_a_run_whose_token_was_cleared_before_execute_is_left_alone(session, tenant):
    # Cancel and the stale-claim sweep clear claim_token. `claim_token = NULL` matches a NULL
    # token, so without a guard the late worker's fenced writes all matched and a CANCELED
    # run was resurrected to RUNNING and executed.
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    session.execute(sa.delete(RunClaim).where(RunClaim.run_id == run.id))
    session.execute(
        sa.update(PipelineRun)
        .where(PipelineRun.id == run.id)
        .values(status=RunStatus.CANCELED, claim_token=None, worker_id=None)
    )
    session.commit()
    registry = MagicMock()

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)

    session.expire_all()
    assert session.get(PipelineRun, run.id).status == RunStatus.CANCELED
    registry.get_source.assert_not_called()


def test_shutdown_after_losing_the_claim_leaves_the_new_owners_run_alone(session, tenant):
    from ferryman.worker.signals import ShutdownFlag

    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    run.claim_token = uuid.uuid4()
    session.commit()
    theirs = uuid.uuid4()
    flag = ShutdownFlag()

    def reclaimed_elsewhere(*_):
        flag.set()
        session.execute(
            sa.update(PipelineRun)
            .where(PipelineRun.id == run.id)
            .values(claim_token=theirs, worker_id="other", status=RunStatus.RUNNING)
        )
        session.commit()

    records = [Record(stream="users", data={"id": i}, extracted_at=datetime.now(timezone.utc)) for i in (1, 2)]
    fake_dst = fake_destination()
    fake_dst.write_staging.side_effect = reclaimed_elsewhere
    registry = fake_registry(_make_fake_source(records=records), fake_dst)

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=1, shutdown=flag).execute(
        run.id
    )

    session.expire_all()
    run = session.get(PipelineRun, run.id)
    assert (run.status, run.claim_token, run.worker_id) == (RunStatus.RUNNING, theirs, "other")
    assert session.get(RunClaim, run.id) is not None


def test_shutdown_during_the_merge_lets_it_finish(session, tenant):
    from ferryman.worker.signals import ShutdownFlag

    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    flag = ShutdownFlag()
    fake_dst = fake_destination()
    fake_dst.merge_to_final.side_effect = lambda **kw: (flag.set(), WriteResult(1, 0))[1]
    registry = fake_registry(_make_fake_source(), fake_dst)

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", shutdown=flag).execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED


@pytest.fixture
def file_session(tmp_path):
    # The heartbeat thread opens its own connection, which in-memory SQLite would give a
    # separate empty database.
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from ferryman.db.base import Base
    from ferryman.db.models.tenant import Tenant

    engine = create_engine(f"sqlite:///{tmp_path / 'exec.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        t = Tenant(id=uuid.uuid4(), name="t")
        s.add(t)
        s.commit()
        yield s, t
    engine.dispose()


def test_live_run_survives_the_stale_claim_sweep_during_a_long_merge(file_session):
    # C-02: claimed_at used to be refreshed only when an extract batch filled, so a merge
    # longer than the stale threshold was swept back to QUEUED and run by a second worker.
    import time

    from sqlalchemy.orm import Session

    from ferryman.scheduler.service import SchedulerService

    session, tenant = file_session
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    session.execute(
        sa.update(RunClaim)
        .where(RunClaim.run_id == run.id)
        .values(claimed_at=datetime.now(timezone.utc) - timedelta(seconds=700))
    )
    session.commit()
    swept = {}

    def long_merge(**kw):
        time.sleep(1.5)
        with Session(session.get_bind()) as sched_session:
            SchedulerService(sched_session, stale_claim_threshold_seconds=1).tick()
            swept["status"] = sched_session.scalar(sa.select(PipelineRun.status).where(PipelineRun.id == run.id))
        return WriteResult(1, 0)

    fake_dst = fake_destination()
    fake_dst.merge_to_final.side_effect = long_merge
    registry = fake_registry(_make_fake_source(), fake_dst)

    RunExecutor(
        session=session,
        registry=registry,
        worker_id="batch-worker-0",
        heartbeat_interval_seconds=0.1,
    ).execute(run.id)

    assert swept["status"] == RunStatus.MERGING, "sweep must leave a live run alone"
    session.expire_all()
    assert session.get(PipelineRun, run.id).status == RunStatus.SUCCEEDED
    assert session.get(RunClaim, run.id) is None


def test_the_heartbeat_keeps_the_worker_live_through_a_long_merge(file_session):
    # The worker's loop is blocked in execute() for the whole run, so without these beats a
    # merge longer than the liveness limit would get a healthy worker restarted mid-merge.
    import time

    from ferryman.ops import Progress

    session, tenant = file_session
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    progress = MagicMock(spec=Progress)

    def long_merge(**kw):
        time.sleep(0.5)
        return WriteResult(1, 0)

    fake_dst = fake_destination()
    fake_dst.merge_to_final.side_effect = long_merge
    registry = fake_registry(_make_fake_source(), fake_dst)

    RunExecutor(
        session=session,
        registry=registry,
        worker_id="batch-worker-0",
        heartbeat_interval_seconds=0.1,
        progress=progress,
    ).execute(run.id)

    assert progress.beat.call_count >= 3


def test_incremental_first_run_no_cursor_then_writes_checkpoint(session, tenant):
    pipeline, run, sc, dc = _make_incremental_pipeline(session, tenant)
    t1 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    t2 = datetime(2026, 1, 2, tzinfo=timezone.utc)
    registry, fake_src, _ = _inc_registry([_ts_rec(1, "Alice", t1), _ts_rec(2, "Bob", t2)], WriteResult(2, 0))
    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    executor.execute(run.id)

    state = fake_src.extract.call_args.args[1]
    assert state.cursor_column == "updated_at"
    assert state.cursor_value is None
    assert state.inclusive is True

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED
    assert run.checkpoint_data == {"cursor_column": "updated_at", "cursor_value": t2.isoformat()}


@pytest.mark.parametrize(
    "low, high, stored",
    [
        (date(2026, 1, 1), date(2026, 1, 2), "2026-01-02"),
        (Decimal("1.50"), Decimal("12345678901234567.0123456789"), "12345678901234567.0123456789"),
        (time(9, 0), time(17, 30, 0, 250000), "17:30:00.250000"),
        (uuid.UUID(int=1), uuid.UUID(int=2), str(uuid.UUID(int=2))),
    ],
)
def test_incremental_checkpoints_every_cursor_type(session, tenant, low, high, stored):
    # H-06: only datetime was serialized; a date or numeric cursor raised TypeError on the
    # SUCCEEDED commit, after the merge had already been written, so every run reloaded
    # the table and failed again.
    pipeline, run, sc, dc = _make_incremental_pipeline(session, tenant)
    registry, _, _ = _inc_registry([_ts_rec(1, "a", low), _ts_rec(2, "b", high)], WriteResult(2, 0))
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)
    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert run.checkpoint_data == {"cursor_column": "updated_at", "cursor_value": stored}


@pytest.mark.parametrize("order", ["infinite_first", "infinite_last", "only_infinite"])
def test_incremental_server_text_never_becomes_the_watermark(session, tenant, order):
    # An infinite timestamp arrives as ServerText. As the watermark it would end every later
    # read (nothing compares past "infinity"); it must be skipped wherever it appears.
    from ferryman.connectors.base import ServerText

    pipeline, run, sc, dc = _make_incremental_pipeline(session, tenant)
    finite = datetime(2026, 1, 1, tzinfo=timezone.utc)
    recs = {
        "infinite_first": [_ts_rec(1, "a", ServerText("infinity")), _ts_rec(2, "b", finite)],
        "infinite_last": [_ts_rec(2, "b", finite), _ts_rec(1, "a", ServerText("infinity"))],
        "only_infinite": [_ts_rec(1, "a", ServerText("infinity"))],
    }[order]
    registry, _, _ = _inc_registry(recs, WriteResult(len(recs), 0))
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)
    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    expected = None if order == "only_infinite" else finite.isoformat()
    assert run.checkpoint_data["cursor_value"] == expected


@pytest.mark.parametrize("kind", [float, Decimal])
@pytest.mark.parametrize("odd", ["nan", "inf", "-inf"])
@pytest.mark.parametrize("first", [True, False])
def test_a_nan_or_an_infinite_number_never_becomes_the_watermark(session, tenant, kind, odd, first):
    # As a float each was written as JSON no Postgres takes, so the run failed at its last commit
    # and on every retry; an infinite one would be past every later value.
    pipeline, run, sc, dc = _make_incremental_pipeline(session, tenant)
    recs = [_ts_rec(1, "a", kind(odd)), _ts_rec(2, "b", kind("2.5")), _ts_rec(3, "c", kind("1.5"))]
    recs = recs if first else [*recs[1:], recs[0]]
    registry, _, _ = _inc_registry(recs, WriteResult(3, 0))
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)
    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert run.checkpoint_data["cursor_value"] == (2.5 if kind is float else "2.5")


def test_a_numeric_past_a_floats_range_becomes_the_watermark(session, tenant):
    pipeline, run, sc, dc = _make_incremental_pipeline(session, tenant)
    registry, _, _ = _inc_registry(
        [_ts_rec(1, "a", Decimal("1.5")), _ts_rec(2, "b", Decimal("1e400"))], WriteResult(2, 0)
    )
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)
    session.refresh(run)
    assert Decimal(run.checkpoint_data["cursor_value"]) == Decimal("1e400")


def test_incremental_unserializable_cursor_is_a_config_error_before_merge(session, tenant):
    # psycopg2 returns bytea as memoryview, which can't be stored as a watermark.
    pipeline, run, sc, dc = _make_incremental_pipeline(session, tenant)
    registry, _, fake_dst = _inc_registry([_ts_rec(1, "a", memoryview(b"\x00\x01"))], WriteResult(1, 0))
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)
    session.refresh(run)
    assert run.status == RunStatus.CONFIG_ERROR
    assert "updated_at" in run.error_message
    fake_dst.merge_to_final.assert_not_called()


def test_incremental_binary_cursor_is_stored_as_hex(session, tenant):
    # A SQL Server rowversion cursor arrives as bytes, which json can't hold: every run
    # ended CONFIG_ERROR. Stored as a \x-prefixed hex string, which the source binds back.
    pipeline, run, sc, dc = _make_incremental_pipeline(session, tenant)
    records = [_ts_rec(1, "a", b"\x00\x00\x07\xd1"), _ts_rec(2, "b", b"\x00\x00\x07\xd3")]
    registry, _, _ = _inc_registry(records, WriteResult(2, 0))
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)
    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert run.checkpoint_data == {"cursor_column": "updated_at", "cursor_value": "\\x000007d3"}


def test_incremental_second_run_loads_prior_checkpoint(session, tenant):
    pipeline, run, sc, dc = _make_incremental_pipeline(session, tenant)
    t_prev = datetime(2026, 1, 5, tzinfo=timezone.utc)
    prior = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=pipeline.id,
        status=RunStatus.SUCCEEDED,
        queued_at=datetime.now(timezone.utc) - timedelta(hours=1),
        checkpoint_data={"cursor_column": "updated_at", "cursor_value": t_prev.isoformat()},
    )
    session.add(prior)
    session.commit()

    registry, fake_src, _ = _inc_registry([], WriteResult(0, 0))
    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    executor.execute(run.id)

    state = fake_src.extract.call_args.args[1]
    assert state.cursor_value == t_prev.isoformat()


def test_incremental_append_uses_exclusive_boundary(session, tenant):
    pipeline, run, sc, dc = _make_incremental_pipeline(session, tenant, write_mode=WriteMode.APPEND)
    registry, fake_src, _ = _inc_registry([], WriteResult(0, 0))
    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    executor.execute(run.id)
    assert fake_src.extract.call_args.args[1].inclusive is False


def test_incremental_zero_rows_carries_watermark_forward(session, tenant):
    pipeline, run, sc, dc = _make_incremental_pipeline(session, tenant)
    t_prev = datetime(2026, 1, 5, tzinfo=timezone.utc)
    prior = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=pipeline.id,
        status=RunStatus.SUCCEEDED,
        queued_at=datetime.now(timezone.utc) - timedelta(hours=1),
        checkpoint_data={"cursor_column": "updated_at", "cursor_value": t_prev.isoformat()},
    )
    session.add(prior)
    session.commit()

    registry, _, _ = _inc_registry([], WriteResult(0, 0))
    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    executor.execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED
    assert run.checkpoint_data["cursor_value"] == t_prev.isoformat()


def test_incremental_failed_run_does_not_write_checkpoint(session, tenant):
    pipeline, run, sc, dc = _make_incremental_pipeline(session, tenant)
    registry, _, _ = _inc_registry(RuntimeError("boom"))
    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    executor.execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.FAILED
    assert run.checkpoint_data is None


def test_incremental_cursor_column_missing_from_the_source_is_a_config_error(session, tenant):
    # M-06: a typo'd cursor column was never checked against discover(); max_cursor stayed
    # None, so every run silently re-read the whole table and reported SUCCEEDED.
    pipeline, run, sc, dc = _make_incremental_pipeline(session, tenant, read_config={"cursor_column": "updated_att"})
    registry, fake_src, fake_dst = _inc_registry([_ts_rec(1, "a", datetime.now(timezone.utc))])
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)
    session.refresh(run)
    assert run.status == RunStatus.CONFIG_ERROR
    assert "updated_att" in run.error_message
    fake_src.extract.assert_not_called()
    fake_dst.prepare_staging_table.assert_not_called()


def test_incremental_missing_cursor_column_fails(session, tenant):
    pipeline, run, sc, dc = _make_incremental_pipeline(session, tenant, read_config={})
    registry, fake_src, _ = _inc_registry([], WriteResult(0, 0))
    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    executor.execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.CONFIG_ERROR
    assert "cursor_column" in run.error_message
    # The check is pre-flight: no connection opened.
    fake_src.connect.assert_not_called()


def test_executor_cdc_calls_apply_changes(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    pipeline.read_strategy = ReadStrategy.CDC
    pipeline.write_mode = WriteMode.MERGE
    pipeline.delete_strategy = DeleteStrategy.HARD_DELETE
    session.commit()

    fake_src = MagicMock()
    fake_src.reads_in_parts = False
    fake_src.declares_keys = False
    fake_src.part_problem.return_value = None
    fake_src.discovery_checkpoint.return_value = None
    fake_src.supported_strategies = [ReadStrategy.CDC]
    fake_src.replica_identity_columns.return_value = {"id"}
    fake_src.discover.return_value = SourceSchema(stream="users", columns={"id": "integer"})
    fake_src.extract.return_value = iter(
        [
            Record(
                stream="users",
                data={"id": 1, "name": "A"},
                extracted_at=datetime.now(timezone.utc),
                operation=Operation.INSERT,
            ),
            Record(
                stream="users",
                data={"id": 2, "name": "B"},
                extracted_at=datetime.now(timezone.utc),
                operation=Operation.DELETE,
            ),
        ]
    )
    fake_src.checkpoint.return_value = None
    fake_dst = fake_destination()
    fake_dst.apply_changes.return_value = WriteResult(1, 0)

    registry = fake_registry(fake_src, fake_dst)

    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    executor.execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED
    fake_dst.apply_changes.assert_called_once()
    fake_dst.merge_to_final.assert_not_called()
    assert fake_dst.apply_changes.call_args.args[3] == DeleteStrategy.HARD_DELETE


def test_executor_cdc_loads_and_persists_lsn_checkpoint(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    pipeline.read_strategy = ReadStrategy.CDC
    pipeline.write_mode = WriteMode.MERGE
    pipeline.delete_strategy = DeleteStrategy.HARD_DELETE
    session.commit()

    prior = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=pipeline.id,
        status=RunStatus.SUCCEEDED,
        queued_at=datetime.now(timezone.utc) - timedelta(hours=1),
        checkpoint_data={"lsn": 100},
    )
    session.add(prior)
    session.commit()

    fake_src = MagicMock()
    fake_src.reads_in_parts = False
    fake_src.declares_keys = False
    fake_src.part_problem.return_value = None
    fake_src.discovery_checkpoint.return_value = None
    fake_src.supported_strategies = [ReadStrategy.CDC]
    fake_src.replica_identity_columns.return_value = {"id"}
    fake_src.discover.return_value = SourceSchema(stream="users", columns={"id": "integer"})
    fake_src.extract.return_value = iter(
        [
            Record(
                stream="users",
                data={"id": 1, "name": "A"},
                extracted_at=datetime.now(timezone.utc),
                operation=Operation.INSERT,
            ),
        ]
    )
    fake_src.checkpoint.return_value = {"lsn": 200}
    fake_dst = fake_destination()
    fake_dst.apply_changes.return_value = WriteResult(1, 0)

    registry = fake_registry(fake_src, fake_dst)

    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    executor.execute(run.id)

    state = fake_src.extract.call_args.args[1]
    assert state.lsn == 100
    assert state.checkpoint == {"lsn": 100}  # whole, for a source whose position isn't an LSN
    assert state.slot == f"dr_slot_{pipeline.id.hex}"

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED
    assert run.checkpoint_data == {"lsn": 200}


# #182: SQL Server's change tracking is a change read like CDC: its changes are applied, its full
# snapshot deletes what the source no longer has, and its version is the next run's position.
def test_executor_applies_change_tracking_and_saves_its_version(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    pipeline.read_strategy = ReadStrategy.CHANGE_TRACKING
    pipeline.write_mode = WriteMode.MERGE
    pipeline.delete_strategy = DeleteStrategy.HARD_DELETE
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.SUCCEEDED,
            queued_at=datetime.now(timezone.utc) - timedelta(hours=1),
            checkpoint_data={"version": 7},
        )
    )
    session.commit()

    fake_src = MagicMock()
    fake_src.reads_in_parts = False
    fake_src.declares_keys = False
    fake_src.part_problem.return_value = None
    fake_src.discovery_checkpoint.return_value = None
    fake_src.supported_strategies = [ReadStrategy.CHANGE_TRACKING]
    fake_src.cdc_prerequisite_problems.return_value = []
    fake_src.discover.return_value = SourceSchema(
        stream="users",
        columns={"id": "integer"},
        not_null={"id"},
        primary_key=["id"],
    )
    fake_src.has_unique_key.return_value = True
    fake_src.extract.return_value = iter(
        [
            Record(stream="users", data={"id": 2}, extracted_at=datetime.now(timezone.utc), operation=Operation.DELETE),
        ]
    )
    fake_src.extracted_full_snapshot.return_value = True
    fake_src.checkpoint.return_value = {"version": 9}
    fake_dst = fake_destination()
    fake_dst.apply_changes.return_value = WriteResult(0, 0)
    registry = fake_registry(fake_src, fake_dst)

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100).execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert fake_src.extract.call_args.args[1].checkpoint == {"version": 7}
    fake_src.cdc_prerequisite_problems.assert_called_once_with("users")
    fake_dst.merge_to_final.assert_not_called()
    assert fake_dst.apply_changes.call_args.args[3] == DeleteStrategy.HARD_DELETE
    assert fake_dst.apply_changes.call_args.kwargs["full_snapshot"] is True
    assert run.checkpoint_data == {"version": 9}


def test_executor_handles_binary_column_values(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    fake_src = MagicMock()
    fake_src.reads_in_parts = False
    fake_src.declares_keys = False
    fake_src.part_problem.return_value = None
    fake_src.discovery_checkpoint.return_value = None
    fake_src.supported_strategies = [ReadStrategy.FULL_LOAD, ReadStrategy.INCREMENTAL]
    fake_src.discover.return_value = SourceSchema(stream="users", columns={"id": "integer", "blob": "bytea"})
    fake_src.extract.return_value = iter(
        [
            Record(stream="users", data={"id": 1, "blob": b"\x00\x01\x02"}, extracted_at=datetime.now(timezone.utc)),
        ]
    )
    fake_dst = fake_destination(written=WriteResult(1, 0))
    registry = fake_registry(fake_src, fake_dst)

    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    executor.execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED, run.error_message


def test_executor_fails_fast_on_unsupported_capability(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)  # delete_strategy=SOFT_DELETE
    fake_src = MagicMock()
    fake_src.reads_in_parts = False
    fake_src.declares_keys = False
    fake_src.part_problem.return_value = None
    fake_src.discovery_checkpoint.return_value = None
    fake_src.supported_strategies = [ReadStrategy.FULL_LOAD]
    fake_dst = MagicMock()
    fake_dst.supported_write_modes = [WriteMode.MERGE]
    fake_dst.supported_delete_strategies = [DeleteStrategy.IGNORE]  # excludes SOFT_DELETE

    registry = fake_registry(fake_src, fake_dst)

    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    executor.execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.CONFIG_ERROR
    assert "delete_strategy" in run.error_message
    fake_src.connect.assert_not_called()
    fake_dst.connect.assert_not_called()

    claim = session.scalar(sa.select(RunClaim).where(RunClaim.run_id == run.id))
    assert claim is None


_SECRET_SCHEMA = {
    "type": "object",
    "properties": {
        "host": {"type": "string"},
        "password": {"type": "string", "x-secret": True},
    },
}


def test_executor_resolves_secret_references(session, tenant, monkeypatch):
    monkeypatch.setenv("FERRYMAN_SECRET_DB_PASSWORD", "s3cret")
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    sc.config = {"host": "localhost", "password": "kv:db-password"}
    session.commit()

    fake_src = _make_fake_source()
    fake_src.config_schema = _SECRET_SCHEMA
    fake_dst = fake_destination(written=WriteResult(1, 0))
    registry = fake_registry(fake_src, fake_dst)

    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    executor.execute(run.id)

    fake_src.connect.assert_called_once_with({"host": "localhost", "password": "s3cret"})


def test_executor_missing_secret_is_config_error(session, tenant, monkeypatch):
    monkeypatch.delenv("FERRYMAN_SECRET_DB_PASSWORD", raising=False)
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    sc.config = {"password": "kv:db-password"}
    session.commit()

    fake_src = _make_fake_source()
    fake_src.config_schema = _SECRET_SCHEMA
    fake_dst = fake_destination(written=WriteResult(1, 0))
    registry = fake_registry(fake_src, fake_dst)

    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    executor.execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.CONFIG_ERROR
    fake_src.connect.assert_not_called()
    assert session.scalar(sa.select(RunClaim).where(RunClaim.run_id == run.id)) is None


def test_executor_does_not_resolve_refs_in_non_secret_fields(session, tenant, monkeypatch):
    # A resolved ref in `host` would come back as plaintext in the connect error stored in
    # run.error_message, which GET /runs returns to every member of the tenant.
    monkeypatch.setenv("FERRYMAN_SECRET_DB_PASSWORD", "s3cret")
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    sc.config = {"host": "kv:db-password"}
    session.commit()

    fake_src = _make_fake_source()
    fake_src.config_schema = _SECRET_SCHEMA
    fake_dst = fake_destination(written=WriteResult(1, 0))
    registry = fake_registry(fake_src, fake_dst)

    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    executor.execute(run.id)

    fake_src.connect.assert_called_once_with({"host": "kv:db-password"})


def test_executor_refuses_another_tenants_secret(session, tenant):
    from cryptography.fernet import Fernet

    from ferryman.db.models.secret import Secret
    from ferryman.db.models.tenant import Tenant
    from ferryman.secrets import DbSecretResolver

    fernet = Fernet(Fernet.generate_key())
    other = Tenant(id=uuid.uuid4(), name="other")
    session.add(other)
    session.flush()
    theirs = Secret(tenant_id=other.id, name="password", ciphertext=fernet.encrypt(b"their-secret"))
    session.add(theirs)
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    sc.config = {"host": "localhost", "password": f"kv:{theirs.id.hex}"}
    session.commit()

    fake_src = _make_fake_source()
    fake_src.config_schema = _SECRET_SCHEMA
    fake_dst = fake_destination(written=WriteResult(1, 0))
    registry = fake_registry(fake_src, fake_dst)

    executor = RunExecutor(
        session=session,
        registry=registry,
        worker_id="batch-worker-0",
        batch_size=100,
        secret_resolver=DbSecretResolver(session, fernet),
    )
    executor.execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.CONFIG_ERROR
    assert "their-secret" not in run.error_message
    fake_src.connect.assert_not_called()


def _with_cloud_credential(session, tenant, sc, fernet):
    from ferryman.db.models.cloud_credential import CloudCredential
    from ferryman.db.models.secret import Secret

    secret = Secret(tenant_id=tenant.id, name="cloud:prod", ciphertext=fernet.encrypt(b"cloud-secret"))
    session.add(secret)
    session.flush()
    credential = CloudCredential(
        tenant_id=tenant.id,
        name="prod",
        provider="azure",
        secret_id=secret.id,
        access_teams=[],
        settings={"directory_id": "contoso.onmicrosoft.com", "client_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"},
    )
    session.add(credential)
    session.flush()
    sc.config = {"host": "prod.postgres.database.azure.com", "user": "app", "sslmode": "require"}
    sc.cloud_credential_id = credential.id
    session.commit()


@pytest.mark.parametrize("refused", [False, True])
def test_a_run_signs_in_with_a_token_from_the_connection_s_cloud_credential(session, tenant, monkeypatch, refused):
    from cryptography.fernet import Fernet

    from ferryman import cloud
    from ferryman.secrets import DbSecretResolver

    fernet = Fernet(Fernet.generate_key())
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    _with_cloud_credential(session, tenant, sc, fernet)

    def token(settings, secret, scope):
        assert (secret, scope) == ("cloud-secret", cloud.AZURE_POSTGRES_SCOPE)
        if refused:
            raise CloudError("Microsoft Entra refused the sign-in: AADSTS7000215: Invalid client secret provided.")
        return "fresh-token"

    monkeypatch.setattr(cloud, "azure_token", token)
    fake_src = _make_fake_source()
    fake_src.config_schema = _SECRET_SCHEMA
    fake_src.cloud_database = cloud.POSTGRES
    fake_src.cloud_replaces = ("password",)
    fake_src.cloud_token = None
    registry = fake_registry(fake_src, fake_destination(written=WriteResult(1, 0)))
    RunExecutor(
        session=session,
        registry=registry,
        worker_id="batch-worker-0",
        batch_size=100,
        secret_resolver=DbSecretResolver(session, fernet),
    ).execute(run.id)

    session.refresh(run)
    if refused:
        # Not a config error: a secret renewed in Azure, or Entra answering again, fixes it.
        assert run.status == RunStatus.FAILED
        assert "AADSTS7000215" in run.error_message
        fake_src.connect.assert_not_called()
    else:
        assert run.status == RunStatus.SUCCEEDED
        assert fake_src.cloud_token == "fresh-token"
        assert "password" not in fake_src.connect.call_args.args[0]


def test_executor_fails_on_unknown_connector(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)

    registry = MagicMock()
    registry.source_type.side_effect = KeyError("Source connector not found: fake")

    executor = RunExecutor(
        session=session,
        registry=registry,
        worker_id="batch-worker-0",
        batch_size=100,
    )
    executor.execute(run.id)  # must not raise

    session.refresh(run)
    assert run.status == RunStatus.FAILED
    assert run.error_message
    assert run.completed_at is not None

    claim = session.scalar(sa.select(RunClaim).where(RunClaim.run_id == run.id))
    assert claim is None


def test_executor_fails_when_pipeline_missing(session, tenant):
    # A state Postgres's foreign key forbids; the executor still must not crash on it.
    session.commit()
    session.execute(sa.text("PRAGMA foreign_keys=OFF"))
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=uuid.uuid4(),
        status=RunStatus.CLAIMED,
        queued_at=datetime.now(timezone.utc),
        worker_id="batch-worker-0",
        claim_token=uuid.uuid4(),
    )
    session.add(run)
    session.commit()
    claim = RunClaim(run_id=run.id, worker_id="batch-worker-0")
    session.add(claim)
    session.commit()

    registry = MagicMock()
    executor = RunExecutor(
        session=session,
        registry=registry,
        worker_id="batch-worker-0",
        batch_size=100,
    )
    executor.execute(run.id)  # must not raise

    session.refresh(run)
    assert run.status == RunStatus.CONFIG_ERROR
    assert run.error_message

    claim = session.get(RunClaim, run.id)
    assert claim is None


def test_executor_batches_large_extraction(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)

    # 3 records with batch_size=2 — exercises the full-batch path
    records = [
        Record(
            stream="users",
            data={"id": i, "name": f"User{i}"},
            extracted_at=datetime.now(timezone.utc),
        )
        for i in range(1, 4)
    ]
    fake_src = _make_fake_source(records=records)
    fake_dst = fake_destination(written=WriteResult(3, 0))

    registry = fake_registry(fake_src, fake_dst)

    executor = RunExecutor(
        session=session,
        registry=registry,
        worker_id="batch-worker-0",
        batch_size=2,
    )
    executor.execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED
    assert run.records_extracted == 3

    # Two write_staging calls: one full batch (2 records), one tail batch (1 record)
    assert fake_dst.write_staging.call_count == 2
    first_batch_records = list(fake_dst.write_staging.call_args_list[0].args[1])
    second_batch_records = list(fake_dst.write_staging.call_args_list[1].args[1])
    assert len(first_batch_records) == 2, "Full batch must deliver 2 records, not 0"
    assert len(second_batch_records) == 1


def test_a_run_keeps_how_long_it_read_and_how_long_it_staged(session, tenant, mocker):
    # The time inside the destination's staging writes is the staging; the rest of the extract is
    # the read. The clock is the executor's, moved by the source and the destination.
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    clock = [1000.0]
    mocker.patch("ferryman.worker.executor.time_module.monotonic", side_effect=lambda: clock[0])

    def rows():
        for i in range(1, 4):
            clock[0] += 2.0
            yield Record(stream="users", data={"id": i, "name": f"User{i}"}, extracted_at=datetime.now(timezone.utc))

    def staged(*_):
        clock[0] += 5.0

    fake_src = _make_fake_source()
    fake_src.extract.return_value = rows()
    fake_dst = fake_destination(written=WriteResult(3, 0))
    fake_dst.write_staging.side_effect = staged

    RunExecutor(session=session, registry=fake_registry(fake_src, fake_dst), worker_id="w", batch_size=2).execute(
        run.id
    )

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED
    assert run.stage_seconds == 10.0
    assert run.read_seconds == 6.0


def _users(count: int) -> list[Record]:
    return [
        Record(
            stream="users",
            data={"id": i, "name": f"User{i}"},
            extracted_at=datetime.now(timezone.utc),
        )
        for i in range(1, count + 1)
    ]


def _run_with_staging_probe(session, tenant, count, *, preset=0, fail_on_call=None):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    run.records_extracted = preset
    session.commit()
    seen = []

    def probe(*args):
        seen.append(session.scalar(sa.select(PipelineRun.records_extracted).where(PipelineRun.id == run.id)))
        if fail_on_call is not None and len(seen) == fail_on_call:
            raise RuntimeError("staging failed")

    fake_dst = fake_destination(written=WriteResult(count, 0))
    fake_dst.write_staging.side_effect = probe
    registry = fake_registry(_make_fake_source(records=_users(count)), fake_dst)
    RunExecutor(
        session=session,
        registry=registry,
        worker_id="batch-worker-0",
        batch_size=2,
    ).execute(run.id)
    session.expire_all()
    return session.get(PipelineRun, run.id), seen


def test_the_extracted_count_is_written_after_each_staged_batch(session, tenant):
    run, seen = _run_with_staging_probe(session, tenant, 5)

    assert seen == [0, 2, 4]
    assert run.status == RunStatus.SUCCEEDED
    assert run.records_extracted == 5


def test_a_run_that_starts_again_counts_from_zero(session, tenant):
    # A run handed back or reclaimed keeps its partial count while it waits in the queue.
    run, seen = _run_with_staging_probe(session, tenant, 3, preset=5000)

    assert seen[0] == 0
    assert run.records_extracted == 3


def test_a_failed_run_keeps_the_count_it_had_staged(session, tenant):
    run, seen = _run_with_staging_probe(session, tenant, 5, fail_on_call=3)

    assert run.status == RunStatus.FAILED
    assert run.records_extracted == 4


def _run_with_namespace(session, tenant, *, connection_schema=None, namespace="sales"):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    pipeline.read_config = {"namespace": namespace} if namespace else None
    if connection_schema:
        sc.config = {**sc.config, "schema": connection_schema}
    session.commit()
    fake_src = _make_fake_source()
    fake_src.namespace_key = "schema"
    registry = fake_registry(fake_src, fake_destination(written=WriteResult(1, 0)))
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)
    session.expire_all()
    return session.get(PipelineRun, run.id), fake_src


def test_the_pipelines_namespace_reaches_the_source_connection(session, tenant):
    run, fake_src = _run_with_namespace(session, tenant)

    assert run.status == RunStatus.SUCCEEDED
    assert fake_src.connect.call_args.args[0]["schema"] == "sales"


def test_the_connections_own_namespace_is_left_as_it_is(session, tenant):
    run, fake_src = _run_with_namespace(session, tenant, connection_schema="sales")

    assert run.status == RunStatus.SUCCEEDED
    assert fake_src.connect.call_args.args[0]["schema"] == "sales"


def test_a_pipeline_namespace_that_differs_from_the_connections_is_a_config_error(session, tenant):
    run, fake_src = _run_with_namespace(session, tenant, connection_schema="archive")

    assert run.status == RunStatus.CONFIG_ERROR
    assert "archive" in run.error_message and "sales" in run.error_message
    fake_src.connect.assert_not_called()


def test_a_pipeline_without_a_namespace_connects_with_the_connection_as_it_is(session, tenant):
    run, fake_src = _run_with_namespace(session, tenant, namespace=None)

    assert run.status == RunStatus.SUCCEEDED
    assert "schema" not in fake_src.connect.call_args.args[0]


def _namespaced_dst(existing=("public", "archive"), creatable=True):
    from ferryman.connectors.destinations.postgres import PostgresDestination

    dst = fake_destination(written=WriteResult(1, 0))
    dst.namespace_key = "schema"
    dst.default_namespace = "public"
    dst.namespace_creatable = creatable
    dst.target_schema = PostgresDestination.target_schema
    dst.list_namespaces.return_value = list(existing)
    return dst


def _run_with_target(session, tenant, target_config, *, dest_config=None, **dst_kwargs):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    pipeline.target_config = target_config
    if dest_config:
        dc.config = {**dc.config, **dest_config}
    session.commit()
    dst = _namespaced_dst(**dst_kwargs)
    registry = fake_registry(_make_fake_source(), dst)
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)
    session.expire_all()
    return session.get(PipelineRun, run.id), dst


def test_the_pipelines_target_namespace_reaches_the_destination_connection(session, tenant):
    run, dst = _run_with_target(session, tenant, {"namespace": "archive"})

    assert run.status == RunStatus.SUCCEEDED
    assert dst.connect.call_args.args[0]["schema"] == "archive"


def test_the_destination_writes_the_pipelines_target_table(session, tenant):
    run, dst = _run_with_target(session, tenant, {"table": "users_copy"})

    assert run.status == RunStatus.SUCCEEDED
    assert dst.prepare_staging_table.call_args.args[1] == "users_copy"
    assert dst.merge_to_final.call_args.kwargs["stream"] == "users_copy"


def test_without_a_target_the_destination_writes_the_stream_as_before(session, tenant):
    run, dst = _run_with_target(session, tenant, None)

    assert run.status == RunStatus.SUCCEEDED
    assert dst.prepare_staging_table.call_args.args[1] == "users"
    assert "schema" not in dst.connect.call_args.args[0]


def test_a_target_namespace_that_differs_from_the_destination_connections_is_a_config_error(session, tenant):
    run, dst = _run_with_target(session, tenant, {"namespace": "archive"}, dest_config={"schema": "public"})

    assert run.status == RunStatus.CONFIG_ERROR
    assert "public" in run.error_message and "archive" in run.error_message
    dst.connect.assert_not_called()


def test_a_target_the_destination_does_not_accept_is_a_config_error(session, tenant):
    run, dst = _run_with_target(session, tenant, {"bogus": "x"})

    assert run.status == RunStatus.CONFIG_ERROR
    dst.connect.assert_not_called()


def test_a_destination_namespace_that_does_not_exist_is_a_config_error_not_a_retry(session, tenant):
    run, dst = _run_with_target(session, tenant, {"namespace": "sales"})

    assert run.status == RunStatus.CONFIG_ERROR
    assert "sales" in run.error_message and "does not exist" in run.error_message
    dst.prepare_staging_table.assert_not_called()


def test_the_default_namespace_is_checked_too(session, tenant):
    run, dst = _run_with_target(session, tenant, None, existing=("archive",))

    assert run.status == RunStatus.CONFIG_ERROR
    assert "public" in run.error_message
    dst.prepare_staging_table.assert_not_called()


def test_a_destination_whose_namespaces_cannot_be_missing_is_not_asked(session, tenant):
    run, dst = _run_with_target(session, tenant, {"namespace": "anything"}, creatable=False)

    assert run.status == RunStatus.SUCCEEDED
    dst.list_namespaces.assert_not_called()


def test_executor_config_error_when_source_pk_not_unique(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    fake_src = _make_fake_source()
    fake_src.has_unique_key.return_value = False
    fake_dst = fake_destination(written=WriteResult(1, 0))
    registry = fake_registry(fake_src, fake_dst)

    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    executor.execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.CONFIG_ERROR
    assert "unique" in run.error_message
    fake_dst.prepare_staging_table.assert_not_called()
    assert session.scalar(sa.select(RunClaim).where(RunClaim.run_id == run.id)) is None


def _accepted_key_run(session, tenant, rows, kind="NO_SOURCE_KEY", unique=False):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    pipeline.unverified_key = {"kind": kind, "columns": ["id"], "by": "ada@example.com", "at": "2026-12-02T00:00:00"}
    session.commit()
    now = datetime.now(timezone.utc)
    fake_src = _make_fake_source([Record(stream="users", data=row, extracted_at=now) for row in rows])
    fake_src.declares_keys = True
    fake_src.has_unique_key.return_value = unique
    fake_src.unique_keys.return_value = [["name"]] if kind == "REPLACES_SOURCE_KEY" else []
    fake_dst = fake_destination(written=WriteResult(len(rows), 0))
    registry = fake_registry(fake_src, fake_dst)
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100).execute(run.id)
    session.refresh(run)
    return run, fake_dst


def test_an_accepted_key_runs_where_the_source_cannot_prove_it(session, tenant):
    run, dst = _accepted_key_run(session, tenant, [{"id": 1, "name": "Alice"}, {"id": 2, "name": "Bob"}])
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    dst.merge_to_final.assert_called_once()


def test_two_rows_with_one_accepted_key_end_the_run_before_anything_is_merged(session, tenant):
    # #580: MERGE would keep one of the two and say nothing.
    run, dst = _accepted_key_run(session, tenant, [{"id": 1, "name": "Alice"}, {"id": 1, "name": "Bob"}])
    assert run.status == RunStatus.CONFIG_ERROR
    assert "(id)" in run.error_message and "Alice" not in run.error_message
    dst.merge_to_final.assert_not_called()


def test_a_row_with_no_value_in_an_accepted_key_ends_the_run(session, tenant):
    run, dst = _accepted_key_run(session, tenant, [{"id": None, "name": "Alice"}])
    assert run.status == RunStatus.CONFIG_ERROR
    dst.merge_to_final.assert_not_called()


def test_the_lesser_acceptance_does_not_run_on_a_table_that_declares_a_key(session, tenant):
    # The API records the kind without reading the source, so the run is where a NO_SOURCE_KEY
    # acceptance meets a table that has a key after all: that needs the override permission.
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    pipeline.unverified_key = {"kind": "NO_SOURCE_KEY", "columns": ["id"], "by": "a@example.com", "at": "x"}
    session.commit()
    fake_src = _make_fake_source()
    fake_src.declares_keys = True
    fake_src.has_unique_key.return_value = False
    fake_src.unique_keys.return_value = [["name"]]
    fake_src.discover.return_value = SourceSchema(
        stream="users", columns={"id": "integer", "name": "varchar"}, not_null={"name"}
    )
    fake_dst = fake_destination(written=WriteResult(1, 0))
    RunExecutor(
        session=session, registry=fake_registry(fake_src, fake_dst), worker_id="batch-worker-0", batch_size=100
    ).execute(run.id)
    session.refresh(run)
    assert run.status == RunStatus.CONFIG_ERROR
    assert "pipelines:override_key" in run.error_message
    fake_dst.prepare_staging_table.assert_not_called()


def test_a_key_nobody_accepted_does_not_run_on_a_source_that_declares_keys(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    fake_src = _make_fake_source()
    fake_src.declares_keys = True
    fake_src.has_unique_key.return_value = None  # a view
    fake_dst = fake_destination(written=WriteResult(1, 0))
    RunExecutor(
        session=session, registry=fake_registry(fake_src, fake_dst), worker_id="batch-worker-0", batch_size=100
    ).execute(run.id)
    session.refresh(run)
    assert run.status == RunStatus.CONFIG_ERROR
    assert "it is a view" in run.error_message and "Accept the unverified key" in run.error_message
    fake_dst.prepare_staging_table.assert_not_called()


def test_executor_config_error_when_pk_column_absent(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    fake_src = _make_fake_source()
    fake_src.discover.return_value = SourceSchema(stream="users", columns={"name": "varchar"})
    fake_dst = fake_destination(written=WriteResult(1, 0))
    registry = fake_registry(fake_src, fake_dst)

    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    executor.execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.CONFIG_ERROR
    assert "do not exist" in run.error_message
    fake_dst.prepare_staging_table.assert_not_called()


def test_executor_config_error_on_invalid_connector_config(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)  # sc.config = {"host": "localhost"}
    fake_src = _make_fake_source()
    fake_src.name = "fake"
    fake_src.config_schema = {
        "type": "object",
        "properties": {"host": {"type": "string"}, "dbname": {"type": "string"}},
        "required": ["host", "dbname"],
    }
    fake_dst = fake_destination(written=WriteResult(1, 0))
    registry = fake_registry(fake_src, fake_dst)

    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    executor.execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.CONFIG_ERROR
    assert "config invalid" in run.error_message
    fake_src.connect.assert_not_called()
    assert session.scalar(sa.select(RunClaim).where(RunClaim.run_id == run.id)) is None


def test_executor_config_error_when_source_table_missing(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    fake_src = _make_fake_source()
    fake_src.discover.return_value = SourceSchema(stream="users", columns={})
    fake_dst = fake_destination(written=WriteResult(1, 0))
    registry = fake_registry(fake_src, fake_dst)

    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    executor.execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.CONFIG_ERROR
    assert "not found" in run.error_message
    fake_dst.prepare_staging_table.assert_not_called()


def test_executor_drops_the_slots_this_deployment_no_longer_reads(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    gone = uuid.uuid4()
    session.add(PipelineSlot(pipeline_id=gone))
    session.commit()
    fake_src = _make_fake_source()
    fake_dst = fake_destination(written=WriteResult(1, 0))
    registry = fake_registry(fake_src, fake_dst)

    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    executor.execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    fake_src.drop_slots.assert_called_once_with([gone.hex])


def test_incremental_ignores_checkpoint_from_a_different_cursor_column(session, tenant):
    # Editing cursor_column must not reuse the previous column's watermark: applying an
    # updated_at high-water mark to created_at would silently skip every older row, and
    # the watermark only ever advances. Re-reading is harmless (dedup is on the PK).
    pipeline, run, sc, dc = _make_incremental_pipeline(session, tenant)
    t_prev = datetime(2026, 1, 5, tzinfo=timezone.utc)
    prior = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=pipeline.id,
        status=RunStatus.SUCCEEDED,
        queued_at=datetime.now(timezone.utc) - timedelta(hours=1),
        checkpoint_data={"cursor_column": "updated_at", "cursor_value": t_prev.isoformat()},
    )
    session.add(prior)
    pipeline.read_config = {"cursor_column": "created_at"}
    session.commit()

    registry, fake_src, _ = _inc_registry([], WriteResult(0, 0))
    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    executor.execute(run.id)

    state = fake_src.extract.call_args.args[1]
    assert state.cursor_column == "created_at"
    assert state.cursor_value is None


def test_incremental_reads_no_watermark_from_before_its_connection_moved(session, tenant):
    # #161: switched to FULL_LOAD, moved (no restart for FULL_LOAD), then back to INCREMENTAL on
    # the same cursor: the old place's watermark would skip every row of the new place below it.
    pipeline, run, sc, dc = _make_incremental_pipeline(session, tenant)
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.SUCCEEDED,
            queued_at=datetime.now(timezone.utc) - timedelta(hours=2),
            checkpoint_data={"cursor_column": "updated_at", "cursor_value": "2026-01-05T00:00:00+00:00"},
        )
    )
    pipeline.moved_at = datetime.now(timezone.utc) - timedelta(hours=1)
    session.commit()

    registry, fake_src, _ = _inc_registry([], WriteResult(0, 0))
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100).execute(run.id)

    state = fake_src.extract.call_args.args[1]
    assert (state.cursor_column, state.cursor_value) == ("updated_at", None)


def _failing_commits(session, monkeypatch, failures):
    # The next `failures` commits after arm() raise like a dropped connection.
    from sqlalchemy.exc import OperationalError

    real_commit = session.commit
    state = {"left": 0}

    def commit():
        if state["left"]:
            state["left"] -= 1
            session.rollback()
            raise OperationalError("COMMIT", {}, Exception("server closed the connection"))
        return real_commit()

    monkeypatch.setattr(session, "commit", commit)

    def arm():
        state["left"] = failures

    return arm


def _extract_then_fail(arm):
    def extract(stream, state):
        arm()
        raise RuntimeError("source blew up mid-extract")
        yield  # pragma: no cover

    return extract


def test_terminal_status_write_is_retried(session, tenant, monkeypatch):
    # H-08: one failed commit of FAILED left the run RUNNING forever: the claim was deleted
    # anyway (so the sweeper never saw it), the exception killed the worker, and the
    # active run blocked the pipeline's schedule, Run now, edits and delete.
    import ferryman.worker.executor as executor_mod

    monkeypatch.setattr(executor_mod, "_FINISH_RETRY_DELAY", 0)
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    arm = _failing_commits(session, monkeypatch, failures=1)
    fake_src = _make_fake_source()
    fake_src.extract.side_effect = _extract_then_fail(arm)
    registry = fake_registry(fake_src)

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)

    session.expire_all()
    assert session.get(PipelineRun, run.id).status == RunStatus.FAILED
    assert session.get(RunClaim, run.id) is None


def test_unwritable_terminal_status_keeps_the_claim_for_the_sweeper(session, tenant, monkeypatch):
    import ferryman.worker.executor as executor_mod
    from ferryman.scheduler.service import SchedulerService

    monkeypatch.setattr(executor_mod, "_FINISH_RETRY_DELAY", 0)
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    arm = _failing_commits(session, monkeypatch, failures=100)
    fake_src = _make_fake_source()
    fake_src.extract.side_effect = _extract_then_fail(arm)
    registry = fake_registry(fake_src)

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)  # no raise
    monkeypatch.undo()

    session.expire_all()
    assert session.get(PipelineRun, run.id).status == RunStatus.RUNNING
    claim = session.get(RunClaim, run.id)
    assert claim is not None, "the claim is how the stale sweep finds and re-queues the run"
    claim.claimed_at = datetime.now(timezone.utc) - timedelta(seconds=700)
    session.commit()
    SchedulerService(session=session, stale_claim_threshold_seconds=600).tick()
    session.expire_all()
    assert session.get(PipelineRun, run.id).status == RunStatus.QUEUED


def _metric(name, **labels):
    from prometheus_client import REGISTRY

    return REGISTRY.get_sample_value(name, labels) or 0


def _run_for_metrics(session, tenant, source, write_result=None):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    registry = fake_registry(source, fake_destination(written=write_result))
    RunExecutor(session=session, registry=registry, worker_id="w", batch_size=100).execute(run.id)
    session.refresh(run)
    return run


def test_a_succeeded_run_is_counted_with_the_rows_it_moved(session, tenant):
    before = {
        "succeeded": _metric("ferryman_runs_finished_total", outcome="succeeded"),
        "timed": _metric("ferryman_run_duration_seconds_count", outcome="succeeded"),
        **{k: _metric("ferryman_rows_total", kind=k) for k in ("extracted", "inserted", "updated", "deleted")},
    }
    run = _run_for_metrics(
        session,
        tenant,
        _make_fake_source(),
        WriteResult(
            records_written=5,
            records_skipped=0,
            records_inserted=3,
            records_updated=2,
            records_deleted=4,
        ),
    )
    assert run.status == RunStatus.SUCCEEDED
    assert _metric("ferryman_runs_finished_total", outcome="succeeded") == before["succeeded"] + 1
    assert _metric("ferryman_run_duration_seconds_count", outcome="succeeded") == before["timed"] + 1
    for kind, moved in (("extracted", 1), ("inserted", 3), ("updated", 2), ("deleted", 4)):
        assert _metric("ferryman_rows_total", kind=kind) == before[kind] + moved


def test_a_count_the_metrics_refuse_does_not_fail_a_run_that_succeeded(session, tenant):
    # A driver's "count unknown" (-1): the counter raised after SUCCEEDED was committed, and the
    # handler rewrote the run as FAILED, to be retried and alerted on with its data current (#247).
    failed = _metric("ferryman_runs_finished_total", outcome="failed")
    updated = _metric("ferryman_rows_total", kind="updated")
    run = _run_for_metrics(
        session,
        tenant,
        _make_fake_source(),
        WriteResult(
            records_written=1,
            records_skipped=0,
            records_inserted=-1,
            records_updated=10,
        ),
    )
    assert run.status == RunStatus.SUCCEEDED and run.error_message is None
    assert _metric("ferryman_runs_finished_total", outcome="failed") == failed
    # The count that is known still counts, and the unknown one is stored as unknown: a -1 on
    # the run was subtracted from the totals the API sums.
    assert _metric("ferryman_rows_total", kind="updated") == updated + 10
    assert (run.records_inserted, run.records_updated) == (None, 10)
    assert session.get(RunClaim, run.id) is None


def test_a_run_that_ended_is_never_rewritten_by_its_own_executor(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    executor = RunExecutor(session=session, registry=MagicMock(), worker_id="w", batch_size=100)
    executor._set_run(run.id, run.claim_token, status=RunStatus.SUCCEEDED)
    assert executor._finish(run.id, run.claim_token, RunStatus.FAILED, "late") is False
    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED and run.error_message is None


def test_counts_a_destination_cannot_tell_are_not_counted_as_zero_rows(session, tenant):
    before = _metric("ferryman_rows_total", kind="inserted")
    _run_for_metrics(session, tenant, _make_fake_source(), WriteResult(1, 0))
    assert _metric("ferryman_rows_total", kind="inserted") == before


def test_a_failed_run_is_counted_as_failed_and_moves_no_rows(session, tenant):
    source = _make_fake_source()
    source.extract.side_effect = RuntimeError("connection reset")
    failed = _metric("ferryman_runs_finished_total", outcome="failed")
    extracted = _metric("ferryman_rows_total", kind="extracted")

    run = _run_for_metrics(session, tenant, source)

    assert run.status == RunStatus.FAILED
    assert _metric("ferryman_runs_finished_total", outcome="failed") == failed + 1
    assert _metric("ferryman_rows_total", kind="extracted") == extracted


class _Panic(BaseException):
    # As pyo3_runtime.PanicException is: not an Exception.
    pass


def test_a_panic_in_a_connector_fails_the_run_and_spares_the_worker(session, tenant):
    # It passed `except Exception`, so no status was written, the claim stayed for the sweep and
    # the worker process ended: four crashes ten minutes apart for one run (#248).
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    dst = fake_destination()
    dst.merge_to_final.side_effect = _Panic("called `Option::unwrap()` on a `None` value")
    registry = fake_registry(_make_fake_source(), dst)
    failed = _metric("ferryman_runs_finished_total", outcome="failed")

    RunExecutor(session=session, registry=registry, worker_id="w", batch_size=100).execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.FAILED
    assert "Option::unwrap" in run.error_message
    assert session.get(RunClaim, run.id) is None
    assert _metric("ferryman_runs_finished_total", outcome="failed") == failed + 1


@pytest.mark.parametrize("stop", [KeyboardInterrupt, SystemExit])
def test_a_request_to_stop_the_process_is_not_taken_for_a_failed_run(session, tenant, stop):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    dst = fake_destination()
    dst.merge_to_final.side_effect = stop()
    registry = fake_registry(_make_fake_source(), dst)
    with pytest.raises(stop):
        RunExecutor(session=session, registry=registry, worker_id="w", batch_size=100).execute(run.id)
    session.refresh(run)
    assert run.status == RunStatus.MERGING


def test_a_misconfigured_run_is_counted_as_a_config_error(session, tenant):
    source = _make_fake_source()
    source.discover.return_value = SourceSchema(stream="users", columns={})
    before = _metric("ferryman_runs_finished_total", outcome="config_error")

    run = _run_for_metrics(session, tenant, source)

    assert run.status == RunStatus.CONFIG_ERROR
    assert _metric("ferryman_runs_finished_total", outcome="config_error") == before + 1


def test_a_run_logs_with_its_run_and_pipeline_ids_and_drops_them_after(session, tenant):
    from ferryman.logs import _context

    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    seen = []
    source = _make_fake_source()
    source.extract.side_effect = lambda *a: (seen.append(_context.get()), iter([]))[1]
    registry = fake_registry(source)

    RunExecutor(session=session, registry=registry, worker_id="w", batch_size=100).execute(run.id)

    assert seen == [{"run_id": str(run.id), "pipeline_id": str(pipeline.id)}]
    assert _context.get() == {}


def test_a_run_logs_its_start_and_how_it_finished(session, tenant, mocker):
    log = mocker.patch("ferryman.worker.executor.log")
    _run_for_metrics(session, tenant, _make_fake_source(), WriteResult(1, 0))
    log.info.assert_any_call("Run started (attempt %d)", 1)
    finished = [c for c in log.info.call_args_list if c.args[0].startswith("Run finished")]
    assert [c.args[1] for c in finished] == ["succeeded"]


def test_a_failed_run_logs_its_traceback(session, tenant, mocker):
    log = mocker.patch("ferryman.worker.executor.log")
    source = _make_fake_source()
    source.extract.side_effect = RuntimeError("connection reset")
    _run_for_metrics(session, tenant, source)
    log.exception.assert_called_once_with("Run failed")


def test_a_config_error_logs_its_message_without_a_traceback(session, tenant, mocker):
    log = mocker.patch("ferryman.worker.executor.log")
    source = _make_fake_source()
    source.discover.return_value = SourceSchema(stream="users", columns={})
    _run_for_metrics(session, tenant, source)
    (call,) = [c for c in log.warning.call_args_list if c.args[0].startswith("Run stopped")]
    assert "not found" in str(call.args[1])
    log.exception.assert_not_called()


def _blocked_until_canceled(session, tenant, *, pipeline_limit=None, worker_limit=None, at_close=None, **executor):
    # A merge that never returns on its own, as on a destination lock or a dead network path,
    # until the destination's cancel() interrupts it the way a driver's cancel does.
    import threading

    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    if pipeline_limit is not None:
        session.execute(
            sa.update(Pipeline).where(Pipeline.id == pipeline.id).values(run_timeout_seconds=pipeline_limit)
        )
        session.commit()
    canceled = threading.Event()

    def merge(**kw):
        if not canceled.wait(10):
            raise AssertionError("never canceled")
        raise RuntimeError("canceling statement due to user request")

    fake_dst = fake_destination()
    fake_dst.merge_to_final.side_effect = merge
    fake_dst.cancel.side_effect = canceled.set
    if at_close is not None:
        fake_dst.close.side_effect = lambda: at_close(run.id)
    registry = fake_registry(_make_fake_source(), fake_dst)
    RunExecutor(
        session=session,
        registry=registry,
        worker_id="w",
        heartbeat_interval_seconds=0.1,
        run_timeout_seconds=worker_limit,
        **executor,
    ).execute(run.id)
    session.expire_all()
    return session.get(PipelineRun, run.id), fake_dst


def test_a_run_past_its_pipelines_time_limit_is_failed_and_its_blocked_call_canceled(file_session, mocker):
    session, tenant = file_session
    log = mocker.patch("ferryman.worker.executor.log")
    mocker.patch("ferryman.worker.heartbeat.log")
    timed_out = _metric("ferryman_runs_finished_total", outcome="timed_out")

    run, fake_dst = _blocked_until_canceled(session, tenant, pipeline_limit=1, worker_limit=3600)

    assert run.status == RunStatus.FAILED
    assert run.error_message == "The run exceeded its time limit of 1s and was stopped."
    assert run.claim_token is None
    assert session.get(RunClaim, run.id) is None
    fake_dst.cancel.assert_called_once()
    assert _metric("ferryman_runs_finished_total", outcome="timed_out") == timed_out + 1
    # Not reported as a failure of its own: the canceled call's error is the stop, not a cause.
    log.exception.assert_not_called()


def test_a_run_past_its_time_limit_holds_its_place_until_its_connectors_are_closed(file_session, mocker):
    from sqlalchemy.orm import Session

    session, tenant = file_session
    mocker.patch("ferryman.worker.executor.log")
    mocker.patch("ferryman.worker.heartbeat.log")
    seen: dict = {}

    def at_close(run_id):
        with Session(session.get_bind()) as other:
            seen["hold"] = other.scalar(sa.select(PipelineRun.releasing_until).where(PipelineRun.id == run_id))

    run, fake_dst = _blocked_until_canceled(
        session, tenant, pipeline_limit=1, worker_limit=3600, stale_claim_threshold_seconds=600, at_close=at_close
    )

    assert run.status == RunStatus.FAILED
    assert seen["hold"] is not None, "the expired run held no place while its connectors were open"
    assert run.releasing_until is None


def test_canceling_a_run_interrupts_the_call_it_is_blocked_in(file_session, mocker):
    # The claim's loss was read only between records, so a canceled run's merge ran to its end
    # and committed, the worker claiming nothing else meanwhile (#250).
    import threading

    from sqlalchemy.orm import Session

    session, tenant = file_session
    log = mocker.patch("ferryman.worker.executor.log")
    mocker.patch("ferryman.worker.heartbeat.log")
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    interrupted = threading.Event()

    def merge(**kw):
        # What cancel_run does, from another connection, while the merge is in flight.
        with Session(session.get_bind()) as other:
            other.execute(
                sa.update(PipelineRun)
                .where(PipelineRun.id == run.id)
                .values(status=RunStatus.CANCELED, claim_token=None)
            )
            other.execute(sa.delete(RunClaim).where(RunClaim.run_id == run.id))
            other.commit()
        if not interrupted.wait(10):
            raise AssertionError("never interrupted")
        raise RuntimeError("canceling statement due to user request")

    fake_dst = fake_destination()
    fake_dst.merge_to_final.side_effect = merge
    fake_dst.cancel.side_effect = interrupted.set
    registry = fake_registry(_make_fake_source(), fake_dst)
    lost = _metric("ferryman_runs_finished_total", outcome="claim_lost")
    failed = _metric("ferryman_runs_finished_total", outcome="failed")

    RunExecutor(
        session=session,
        registry=registry,
        worker_id="w",
        heartbeat_interval_seconds=0.1,
    ).execute(run.id)

    session.expire_all()
    after = session.get(PipelineRun, run.id)
    assert after.status == RunStatus.CANCELED and after.error_message is None
    fake_dst.cancel.assert_called_once()
    assert _metric("ferryman_runs_finished_total", outcome="claim_lost") == lost + 1
    assert _metric("ferryman_runs_finished_total", outcome="failed") == failed
    log.exception.assert_not_called()


def test_the_deployment_limit_applies_to_a_pipeline_without_its_own(file_session, mocker):
    session, tenant = file_session
    mocker.patch("ferryman.worker.executor.log")
    mocker.patch("ferryman.worker.heartbeat.log")
    run, _ = _blocked_until_canceled(session, tenant, worker_limit=1)
    assert run.error_message == "The run exceeded its time limit of 1s and was stopped."


def test_a_run_inside_its_limit_is_not_touched(file_session):
    session, tenant = file_session
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    fake_dst = fake_destination(written=WriteResult(1, 0))
    registry = fake_registry(_make_fake_source(), fake_dst)
    RunExecutor(
        session=session,
        registry=registry,
        worker_id="w",
        heartbeat_interval_seconds=0.05,
        run_timeout_seconds=60,
    ).execute(run.id)
    session.expire_all()
    assert session.get(PipelineRun, run.id).status == RunStatus.SUCCEEDED
    fake_dst.cancel.assert_not_called()


@pytest.mark.parametrize("seconds, text", [(86_400, "24h"), (5_400, "1h 30m"), (90, "1m 30s"), (1, "1s")])
def test_a_time_limit_reads_in_hours_minutes_and_seconds(seconds, text):
    from ferryman.worker.heartbeat import time_limit

    assert time_limit(seconds) == text


# Restart from the beginning or a past run --------------------------------------------------


def _with_prior_watermark(session, tenant, pipeline, value):
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.SUCCEEDED,
            queued_at=datetime.now(timezone.utc) - timedelta(hours=1),
            checkpoint_data={"cursor_column": "updated_at", "cursor_value": value},
        )
    )
    session.commit()


def _restart(session, pipeline, restart_from):
    rid = uuid.uuid4()
    session.execute(
        sa.update(Pipeline).where(Pipeline.id == pipeline.id).values(restart_from=restart_from, restart_id=rid)
    )
    session.commit()
    return rid


def _pending(session, pipeline):
    session.expire_all()
    row = session.get(Pipeline, pipeline.id)
    # SQL NULL once cleared, not a stored JSON null, which IS NOT NULL.
    is_null = session.scalar(sa.select(Pipeline.restart_from.is_(None)).where(Pipeline.id == pipeline.id))
    assert is_null == (row.restart_from is None)
    return row.restart_from, row.restart_id


def test_a_restart_from_the_beginning_reads_past_no_watermark_and_is_then_cleared(session, tenant):
    pipeline, run, _, _ = _make_incremental_pipeline(session, tenant)
    _with_prior_watermark(session, tenant, pipeline, "2026-01-05T00:00:00+00:00")
    _restart(session, pipeline, {"from": "start"})
    t = datetime(2026, 1, 9, tzinfo=timezone.utc)
    registry, fake_src, _ = _inc_registry([_ts_rec(1, "a", t)], WriteResult(1, 0))

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100).execute(run.id)

    assert fake_src.extract.call_args.args[1].cursor_value is None
    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED
    assert run.checkpoint_data["cursor_value"] == t.isoformat()
    assert _pending(session, pipeline) == (None, None)


def test_a_rewind_reads_past_the_chosen_run_s_watermark(session, tenant):
    pipeline, run, _, _ = _make_incremental_pipeline(session, tenant)
    _with_prior_watermark(session, tenant, pipeline, "2026-01-05T00:00:00+00:00")
    _restart(
        session,
        pipeline,
        {
            "from": "run",
            "run_id": str(uuid.uuid4()),
            "cursor_column": "updated_at",
            "cursor_value": "2026-01-01T00:00:00+00:00",
            "completed_at": "2026-01-01T00:05:00+00:00",
        },
    )
    registry, fake_src, _ = _inc_registry([], WriteResult(0, 0))

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100).execute(run.id)

    assert fake_src.extract.call_args.args[1].cursor_value == "2026-01-01T00:00:00+00:00"
    session.refresh(run)
    # Nothing past it: the watermark is the rewound one, not the run before the restart.
    assert run.checkpoint_data["cursor_value"] == "2026-01-01T00:00:00+00:00"
    assert _pending(session, pipeline) == (None, None)


def test_a_failed_run_leaves_the_restart_for_its_retry(session, tenant):
    pipeline, run, _, _ = _make_incremental_pipeline(session, tenant)
    rid = _restart(session, pipeline, {"from": "start"})
    registry, _, _ = _inc_registry(RuntimeError("boom"))

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100).execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.FAILED
    assert _pending(session, pipeline) == ({"from": "start"}, rid)


def test_a_restart_set_again_during_the_run_is_not_cleared_by_it(session, tenant):
    pipeline, run, _, _ = _make_incremental_pipeline(session, tenant)
    _restart(session, pipeline, {"from": "start"})
    registry, fake_src, _ = _inc_registry([], WriteResult(0, 0))
    newer = uuid.uuid4()

    def set_again(*_):
        # Committed mid-run, as a second "Restart from…" from the UI would be (in-memory SQLite
        # gives another connection an empty database, so it goes through the same session).
        session.execute(sa.update(Pipeline).where(Pipeline.id == pipeline.id).values(restart_id=newer))
        session.commit()
        return iter([])

    fake_src.extract.side_effect = set_again
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100).execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED
    assert _pending(session, pipeline) == ({"from": "start"}, newer)


def test_a_rewind_on_a_cursor_column_the_pipeline_no_longer_reads_is_a_config_error(session, tenant):
    pipeline, run, _, _ = _make_incremental_pipeline(session, tenant)
    rid = _restart(
        session,
        pipeline,
        {
            "from": "run",
            "run_id": str(uuid.uuid4()),
            "cursor_column": "created_at",
            "cursor_value": "2026-01-01T00:00:00+00:00",
            "completed_at": "2026-01-01T00:05:00+00:00",
        },
    )
    registry, fake_src, _ = _inc_registry([])

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100).execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.CONFIG_ERROR
    assert "'created_at'" in run.error_message and "'updated_at'" in run.error_message
    fake_src.connect.assert_not_called()
    assert _pending(session, pipeline)[1] == rid


def _cdc_run(session, tenant):
    pipeline, run, _, _ = _make_full_pipeline(session, tenant)
    pipeline.read_strategy = ReadStrategy.CDC
    pipeline.delete_strategy = DeleteStrategy.HARD_DELETE
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.SUCCEEDED,
            queued_at=datetime.now(timezone.utc) - timedelta(hours=1),
            checkpoint_data={"lsn": 100},
        )
    )
    session.commit()
    fake_src = MagicMock()
    fake_src.reads_in_parts = False
    fake_src.declares_keys = False
    fake_src.part_problem.return_value = None
    fake_src.discovery_checkpoint.return_value = None
    fake_src.supported_strategies = [ReadStrategy.CDC]
    fake_src.replica_identity_columns.return_value = {"id"}
    fake_src.discover.return_value = SourceSchema(stream="users", columns={"id": "integer"})
    fake_src.extract.return_value = iter([])
    fake_src.checkpoint.return_value = {"lsn": 300}
    fake_dst = fake_destination()
    fake_dst.apply_changes.return_value = WriteResult(0, 0)
    registry = fake_registry(fake_src, fake_dst)
    return pipeline, run, registry, fake_src


def test_a_cdc_restart_from_the_beginning_re_snapshots(session, tenant):
    pipeline, run, registry, fake_src = _cdc_run(session, tenant)
    _restart(session, pipeline, {"from": "start"})

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100).execute(run.id)

    # No position is what makes the source snapshot first, as on a pipeline's first run.
    assert fake_src.extract.call_args.args[1].lsn is None
    assert fake_src.extract.call_args.args[1].checkpoint is None
    session.refresh(run)
    assert (run.status, run.checkpoint_data) == (RunStatus.SUCCEEDED, {"lsn": 300})
    assert _pending(session, pipeline) == (None, None)


def test_a_cdc_pipeline_can_t_rewind_to_a_past_run(session, tenant):
    pipeline, run, registry, fake_src = _cdc_run(session, tenant)
    _restart(
        session,
        pipeline,
        {
            "from": "run",
            "run_id": str(uuid.uuid4()),
            "cursor_column": "updated_at",
            "cursor_value": "x",
            "completed_at": "2026-01-01T00:05:00+00:00",
        },
    )

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100).execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.CONFIG_ERROR
    assert "only an INCREMENTAL read" in run.error_message


# Schema changes and rebuilt columns ------------------------------------------------------


def test_a_rebuild_still_owed_makes_the_run_read_in_full_and_merge_the_refill(session, tenant):
    # The rebuilt column is NULL in rows the watermark would skip, so the run reads past it.
    pipeline, run, sc, dc = _make_incremental_pipeline(session, tenant, write_mode=WriteMode.APPEND)
    t_prev = datetime(2026, 1, 5, tzinfo=timezone.utc)
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.SUCCEEDED,
            queued_at=datetime.now(timezone.utc) - timedelta(hours=1),
            checkpoint_data={"cursor_column": "updated_at", "cursor_value": t_prev.isoformat()},
        )
    )
    pipeline.type_change = TypeChangePolicy.REBUILD
    session.commit()
    registry, fake_src, fake_dst = _inc_registry([], WriteResult(0, 0))
    fake_dst.prepare_staging_table.return_value = SchemaChanges(
        changes=[
            {"column": "name", "change": "kept_as", "from": "text", "to": "integer", "kept_as": "name_before_20261028"}
        ],
        refill=["name"],
    )

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100).execute(run.id)

    assert fake_dst.prepare_staging_table.call_args.kwargs["type_change"] == TypeChangePolicy.REBUILD
    assert fake_src.extract.call_args.args[1].cursor_value is None
    assert fake_dst.merge_to_final.call_args.kwargs["refill"] == ["name"]
    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED
    assert run.schema_changes == fake_dst.prepare_staging_table.return_value.changes
    # With nothing read, the watermark is the full read's: none, not the one it read past.
    assert run.checkpoint_data == {"cursor_column": "updated_at", "cursor_value": None}


def test_a_column_leaving_the_source_is_recorded_once_and_kept_on_the_pipeline(session, tenant, mocker):
    pipeline, first, sc, dc = _make_full_pipeline(session, tenant)
    fake_dst = fake_destination(written=WriteResult(records_written=1, records_skipped=0))
    fake_dst.prepare_staging_table.return_value = SchemaChanges(not_in_source=["legacy"])
    registry = MagicMock()
    registry.destination_type.return_value = registry.get_destination.return_value = fake_dst
    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)

    def run_once():
        run = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.CLAIMED,
            queued_at=datetime.now(timezone.utc),
            worker_id="batch-worker-0",
            claim_token=uuid.uuid4(),
        )
        session.add(run)
        session.commit()
        session.add(RunClaim(run_id=run.id, worker_id="batch-worker-0"))
        session.commit()
        registry.source_type.return_value = registry.get_source.return_value = _make_fake_source()
        executor.execute(run.id)
        session.refresh(run)
        session.refresh(pipeline)
        return run

    registry.source_type.return_value = registry.get_source.return_value = _make_fake_source()
    executor.execute(first.id)
    session.refresh(first)
    session.refresh(pipeline)
    assert first.schema_changes == [{"column": "legacy", "change": "no_longer_in_source"}]
    assert pipeline.columns_not_in_source == ["legacy"]
    # And in the pipeline's schema history, which outlives the run.
    (event,) = session.scalars(sa.select(SchemaChangeEvent)).all()
    assert (event.pipeline_id, event.run_id, event.changes) == (pipeline.id, first.id, first.schema_changes)
    assert event.changed_at == first.started_at

    second = run_once()
    assert second.schema_changes is None
    # A run that changed nothing adds nothing to the history.
    assert session.scalar(sa.select(sa.func.count()).select_from(SchemaChangeEvent)) == 1
    assert pipeline.columns_not_in_source == ["legacy"]

    fake_dst.prepare_staging_table.return_value = SchemaChanges()
    run_once()
    assert pipeline.columns_not_in_source is None


def test_a_run_taken_again_keeps_the_schema_changes_of_its_first_preparation(session, tenant):
    # A run handed back at a graceful stop prepares again and finds the table already changed:
    # its changes, and the history's row that names it, stay; a later change is added to both.
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    added = {"column": "email", "change": "added", "to": "text"}
    widened = {"column": "n", "change": "widened", "from": "integer", "to": "bigint"}
    fake_dst = fake_destination(written=WriteResult(records_written=1, records_skipped=0))
    registry = MagicMock()
    registry.destination_type.return_value = registry.get_destination.return_value = fake_dst
    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)

    def take_again(changes):
        token = uuid.uuid4()
        session.execute(sa.delete(RunClaim).where(RunClaim.run_id == run.id))
        session.execute(
            sa.update(PipelineRun)
            .where(PipelineRun.id == run.id)
            .values(status=RunStatus.CLAIMED, worker_id="batch-worker-0", claim_token=token)
        )
        session.add(RunClaim(run_id=run.id, worker_id="batch-worker-0"))
        session.commit()
        fake_dst.prepare_staging_table.return_value = SchemaChanges(changes=changes)
        registry.source_type.return_value = registry.get_source.return_value = _make_fake_source()
        executor.execute(run.id)
        session.expire_all()
        (event,) = session.scalars(sa.select(SchemaChangeEvent)).all()
        return session.get(PipelineRun, run.id).schema_changes, event.changes

    fake_dst.prepare_staging_table.return_value = SchemaChanges(changes=[added])
    registry.source_type.return_value = registry.get_source.return_value = _make_fake_source()
    executor.execute(run.id)

    assert take_again([]) == ([added], [added])
    assert take_again([widened]) == ([added, widened], [added, widened])


def test_the_destination_is_told_what_to_write_and_what_it_keeps_unwritten_is_recorded(session, tenant):
    # #450, #451: the run sets which of Ferryman's columns the pipeline writes, and its own id for
    # _run_id, before the table is prepared; the ones the table keeps unwritten go on the pipeline.
    pipeline, run, _, _ = _make_full_pipeline(session, tenant)
    pipeline.delete_strategy = DeleteStrategy.SOFT_DELETE
    pipeline.lineage_columns = ["run_id"]
    session.commit()
    fake_dst = fake_destination(written=WriteResult(records_written=1, records_skipped=0))
    seen = {}

    def prepare(*args, **kwargs):
        seen["curated"], seen["run_id"] = fake_dst.curated_columns, fake_dst.run_id
        return SchemaChanges(not_written=["_first_seen_at"])

    fake_dst.prepare_staging_table.side_effect = prepare
    registry = fake_registry(_make_fake_source(), fake_dst)
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100).execute(run.id)
    session.refresh(run)
    session.refresh(pipeline)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert seen == {"curated": frozenset({"_deleted_at", "_run_id"}), "run_id": str(run.id)}
    assert pipeline.columns_not_written == ["_first_seen_at"]


def _lossy_run(session, tenant, lossy, against_table=()):
    pipeline, first, sc, dc = _make_full_pipeline(session, tenant)
    fake_dst = fake_destination(written=WriteResult(records_written=1, records_skipped=0))
    fake_dst.lossy_columns.return_value = list(lossy)
    fake_dst.prepare_staging_table.return_value = SchemaChanges(data_loss=list(against_table))
    registry = MagicMock()
    registry.destination_type.return_value = registry.get_destination.return_value = fake_dst
    registry.source_type.return_value = registry.get_source.return_value = _make_fake_source()
    return pipeline, first, fake_dst, registry


_CUT = {"column": "at", "kind": "FRACTION_CUT", "from": "timestamp(7) without time zone", "to": "x", "key": True}
_ROUNDED = {"column": "id", "kind": "NUMERIC_ROUNDED", "from": "numeric", "to": "decimal(38,18)", "key": False}
_BY = {"by": "a@example.com", "at": "2026-11-19T00:00:00+00:00"}


def test_a_run_stops_on_data_loss_nobody_accepted_before_it_touches_the_table(session, tenant):
    # #264: what the destination's types cut is written only once accepted. The run ends
    # CONFIG_ERROR with the losses kept on the pipeline, and nothing of the destination is asked.
    pipeline, first, fake_dst, registry = _lossy_run(session, tenant, [_ROUNDED, _CUT])
    pipeline.data_loss_acknowledged = [{**_ROUNDED, **_BY}]
    session.commit()
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100).execute(first.id)
    session.refresh(first)
    session.refresh(pipeline)
    assert first.status == RunStatus.CONFIG_ERROR
    assert "holds less than the source has in at" in first.error_message
    assert "two source rows one" in first.error_message
    assert pipeline.data_loss_unacknowledged == [_CUT]
    fake_dst.prepare_staging_table.assert_not_called()
    fake_dst.write_staging.assert_not_called()
    copied, key = fake_dst.lossy_columns.call_args.args
    assert key == pipeline.primary_key_columns and "id" in copied


def test_a_run_stops_on_data_loss_found_against_the_table_before_it_stages_a_row(session, tenant):
    pipeline, first, fake_dst, registry = _lossy_run(session, tenant, [], against_table=[_CUT])
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100).execute(first.id)
    session.refresh(first)
    session.refresh(pipeline)
    assert first.status == RunStatus.CONFIG_ERROR
    assert pipeline.data_loss_unacknowledged == [_CUT]
    fake_dst.write_staging.assert_not_called()
    fake_dst.merge_to_final.assert_not_called()


def test_a_run_that_stops_on_the_table_s_loss_keeps_what_preparing_changed(session, tenant):
    # Preparing may have committed other changes (an added column) before it reported the key
    # column it kept narrower: the run that stops records them, since no later run finds them.
    pipeline, first, fake_dst, registry = _lossy_run(session, tenant, [], against_table=[_CUT])
    added = [{"column": "note", "change": "added", "type": "text"}]
    fake_dst.prepare_staging_table.return_value = SchemaChanges(changes=added, data_loss=[_CUT])
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100).execute(first.id)
    session.refresh(first)
    assert first.status == RunStatus.CONFIG_ERROR
    assert first.schema_changes == added
    (event,) = session.scalars(sa.select(SchemaChangeEvent)).all()
    assert (event.run_id, event.changes) == (first.id, added)
    fake_dst.write_staging.assert_not_called()


def test_a_run_holds_no_lock_on_its_pipeline_while_the_table_is_prepared(session, tenant):
    # A lock held there would make whatever ends the run from outside (a time limit) wait for the
    # destination's DDL: the check before preparing only reads when it refuses nothing. SQLite
    # has no row lock to see, so this watches which read the executor asked for.
    pipeline, first, fake_dst, registry = _lossy_run(session, tenant, [_CUT])
    pipeline.data_loss_acknowledged = [{**_CUT, **_BY}]
    session.commit()
    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    read, asked = executor._unaccepted, []

    def unaccepted(pipeline, found, lock=True):
        asked.append(lock)
        return read(pipeline, found, lock)

    def prepared(*args, **kwargs):
        before.extend(asked)
        return SchemaChanges()

    before: list[bool] = []
    executor._unaccepted = unaccepted
    fake_dst.prepare_staging_table.side_effect = prepared
    executor.execute(first.id)
    session.refresh(first)
    assert first.status == RunStatus.SUCCEEDED, first.error_message
    assert before == [False]
    assert asked == [False, True]


def test_a_run_that_stops_before_preparing_takes_the_lock_only_as_it_ends(session, tenant):
    # No locked read before the table is prepared, whatever the first read finds: an acceptance
    # saved just after it would otherwise leave the lock held through the destination's DDL.
    pipeline, first, fake_dst, registry = _lossy_run(session, tenant, [_CUT])
    executor = RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100)
    read, asked = executor._unaccepted, []

    def unaccepted(pipeline, found, lock=True):
        asked.append(lock)
        return read(pipeline, found, lock)

    executor._unaccepted = unaccepted
    executor.execute(first.id)
    session.refresh(first)
    session.refresh(pipeline)
    assert first.status == RunStatus.CONFIG_ERROR
    assert asked == [False, True]
    assert pipeline.data_loss_unacknowledged == [_CUT]
    fake_dst.prepare_staging_table.assert_not_called()


def test_a_run_writes_once_every_data_loss_is_accepted_and_clears_what_was_waiting(session, tenant):
    pipeline, first, fake_dst, registry = _lossy_run(session, tenant, [_ROUNDED], against_table=[_CUT])
    pipeline.data_loss_acknowledged = [{**_ROUNDED, **_BY}, {**_CUT, **_BY}]
    pipeline.data_loss_unacknowledged = [_CUT]
    session.commit()
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100).execute(first.id)
    session.refresh(first)
    session.refresh(pipeline)
    assert first.status == RunStatus.SUCCEEDED, first.error_message
    assert pipeline.data_loss_unacknowledged is None


def test_a_run_reads_acknowledgements_saved_since_it_began(session, tenant):
    # The run's copy of the pipeline is from its start; one accepted meanwhile stays accepted.
    pipeline, first, fake_dst, registry = _lossy_run(session, tenant, [_CUT])

    def accepted_meanwhile(*args, **kwargs):
        session.execute(
            sa.update(Pipeline).where(Pipeline.id == pipeline.id).values(data_loss_acknowledged=[{**_CUT, **_BY}])
        )
        return [_CUT]

    fake_dst.lossy_columns.side_effect = accepted_meanwhile
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100).execute(first.id)
    session.refresh(first)
    session.refresh(pipeline)
    assert first.status == RunStatus.SUCCEEDED, first.error_message
    assert pipeline.data_loss_unacknowledged is None


@pytest.mark.parametrize("failing", ["cleanup_stale_staging_tables", "drop_slots"])
def test_a_failing_cleanup_keeps_the_columns_no_longer_in_the_source(session, tenant, failing):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    fake_dst = fake_destination(written=WriteResult(records_written=1, records_skipped=0))
    fake_dst.prepare_staging_table.return_value = SchemaChanges(not_in_source=["legacy"])
    fake_src = _make_fake_source()
    getattr(fake_dst if failing == "cleanup_stale_staging_tables" else fake_src, failing).side_effect = RuntimeError(
        "must be owner of table"
    )
    registry = fake_registry(fake_src, fake_dst)

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)

    session.refresh(run)
    session.refresh(pipeline)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert pipeline.columns_not_in_source == ["legacy"]


def test_no_cleanup_runs_while_the_pipelines_row_is_written(session, tenant):
    # A cleanup waits on the customer's databases; an edit, a pause or a cancel waited on the
    # pipeline's row for as long.
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    seen = []

    def spy(conn, cursor, statement, *_):
        if statement.startswith("UPDATE pipelines"):
            seen.append("write")

    fake_dst = fake_destination(written=WriteResult(records_written=1, records_skipped=0))
    fake_dst.prepare_staging_table.return_value = SchemaChanges(not_in_source=["legacy"])
    fake_dst.cleanup_stale_staging_tables.side_effect = lambda _: seen.append("cleanup")
    fake_src = _make_fake_source()
    fake_src.drop_slots.side_effect = lambda _: seen.append("cleanup")
    sa.event.listen(session.get_bind(), "before_cursor_execute", spy)
    try:
        RunExecutor(session=session, registry=fake_registry(fake_src, fake_dst), worker_id="w").execute(run.id)
    finally:
        sa.event.remove(session.get_bind(), "before_cursor_execute", spy)

    assert seen[:3] == ["cleanup", "cleanup", "write"]


def test_a_failure_whose_message_holds_a_nul_is_recorded(session, tenant):
    # The driver refuses it with a ValueError, which left the run active until the sweep.
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)
    fake_src = _make_fake_source()
    fake_src.connect.side_effect = RuntimeError("bad \x00 byte")
    RunExecutor(session=session, registry=fake_registry(fake_src), worker_id="w").execute(run.id)
    session.refresh(run)
    assert run.status == RunStatus.FAILED
    assert "bad \ufffd byte" in run.error_message and "\x00" not in run.error_message


def test_a_full_read_drops_the_watermark_or_the_cdc_position():
    from ferryman.worker.executor import _full_read

    cdc = Pipeline(read_strategy=ReadStrategy.CDC)
    changes = ChangeRead(slot="s", lsn="0/1", table="t", checkpoint={"lsn": "0/1"}, key_columns=["id"])
    assert _full_read(cdc, changes) == ChangeRead(slot="s", lsn=None, table="t", checkpoint=None, key_columns=["id"])
    incremental = Pipeline(read_strategy=ReadStrategy.INCREMENTAL)
    capped = IncrementalRead(
        cursor_column="c",
        cursor_value="v",
        inclusive=True,
        row_limit=5,
        key_columns=["id"],
        resume={"cursor": "v", "key": [1]},
        parts=True,
        rewrites=True,
        discovery={"from": "x"},
    )
    assert _full_read(incremental, capped) == IncrementalRead(cursor_column="c", cursor_value=None, inclusive=True)
    assert _full_read(Pipeline(read_strategy=ReadStrategy.FULL_LOAD), None) is None


def test_a_connection_that_lost_its_role_is_a_config_error(session, tenant):
    # The API refuses taking a role away from a connection pipelines use; one taken anyway (a
    # race, or by hand) stops the run before anything connects.
    pipeline, run, sc, dc = _make_incremental_pipeline(session, tenant)
    sc.is_source, sc.is_destination = False, True
    session.commit()
    registry, fake_src, fake_dst = _inc_registry([], WriteResult(0, 0))
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.CONFIG_ERROR
    assert "Connection 'isrc' is no longer a source" in run.error_message
    fake_src.connect.assert_not_called()
    fake_dst.connect.assert_not_called()


def test_a_run_keeps_what_its_source_said_of_the_streams_size(session, tenant, mocker):
    source = _make_fake_source()
    source.source_stats.return_value = {"documents": 3, "size_kb": 80}

    run, _ = _run_to_success(session, tenant, mocker, fake_src=source)

    assert run.status == RunStatus.SUCCEEDED
    assert run.source_stats == {"documents": 3, "size_kb": 80}


def test_a_source_that_says_nothing_of_its_size_leaves_the_run_without(session, tenant, mocker):
    source = _make_fake_source()
    source.source_stats.return_value = None

    run, _ = _run_to_success(session, tenant, mocker, fake_src=source)

    assert run.status == RunStatus.SUCCEEDED
    assert run.source_stats is None


def _batch(*ids):
    return Batch(
        "users",
        pa.table({"id": [str(i) for i in ids], "name": [None] * len(ids)}),
        datetime.now(timezone.utc),
        "postgres",
    )


def _batch_connectors(batches):
    src = _make_fake_source()
    src.batch_text = "postgres"
    src.parts_by_batches = False
    src.snapshot_by_batches = False
    src.extract_batches.return_value = iter(batches)
    dst = fake_destination(written=WriteResult(records_written=3, records_skipped=0))
    dst.reads_text = frozenset({"postgres"})
    dst.reads_column.return_value = True
    return src, dst


def test_a_full_read_goes_by_batches_when_the_destination_reads_the_sources_text(session, tenant, mocker):
    src, dst = _batch_connectors([_batch(1, 2), _batch(3)])
    run, _ = _run_to_success(session, tenant, mocker, src, dst)

    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert run.records_extracted == 3
    src.extract_batches.assert_called_once_with("users", ["id", "name"], None)
    src.extract.assert_not_called()
    dst.write_staging.assert_not_called()
    assert [c.args[1].count for c in dst.write_batch.call_args_list] == [2, 1]
    assert {c.args[0] for c in dst.write_batch.call_args_list} == {staging_table_name(run.pipeline_id)}


def test_records_among_the_batches_are_staged_as_records_in_the_reads_order(session, tenant, mocker):
    # Rows a source has no text for (a folder's file of another type) come as records between
    # its batches: each is staged its own way, in the order given, and every row is counted.
    at = datetime.now(timezone.utc)
    records = [
        Record("users", {"id": 3, "name": "c", "not_copied": 1}, at),
        Record("users", {"id": 4, "name": "d"}, at),
    ]
    src, dst = _batch_connectors([_batch(1, 2), records, _batch(5)])
    staged: list = []
    dst.write_batch.side_effect = lambda table, batch: staged.append(batch.rows.column("id").to_pylist())
    dst.write_staging.side_effect = lambda table, rows: staged.append([r.data for r in rows])
    run, _ = _run_to_success(session, tenant, mocker, src, dst)

    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert run.records_extracted == 5
    assert staged == [["1", "2"], [{"id": 3, "name": "c", "not_copied": 1}, {"id": 4, "name": "d"}], ["5"]]
    src.extract.assert_not_called()


def _following_changes(session, tenant, src):
    pipeline, run, _, _ = _make_full_pipeline(session, tenant)
    pipeline.read_strategy = ReadStrategy.CDC
    pipeline.write_mode = WriteMode.MERGE
    session.commit()
    src.supported_strategies = [ReadStrategy.CDC]
    src.replica_identity_columns.return_value = {"id"}
    src.snapshot_by_batches = True
    return pipeline, run


def test_a_change_read_with_no_place_takes_its_snapshot_by_batches_and_saves_the_sources_place(session, tenant):
    at = datetime.now(timezone.utc)
    changed = [Record("users", {"id": 2, "name": "b"}, at, operation=Operation.UPDATE)]
    src, dst = _batch_connectors([])
    pipeline, run = _following_changes(session, tenant, src)
    src.extract_snapshot.return_value = iter([_batch(1, 2), changed])
    src.extracted_full_snapshot.return_value = True
    src.checkpoint.return_value = {"version": 9}
    dst.apply_changes.return_value = WriteResult(records_written=2, records_skipped=1)
    RunExecutor(session=session, registry=fake_registry(src, dst), worker_id="w0", batch_size=100).execute(run.id)
    session.refresh(run)

    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert run.records_extracted == 3
    (stream, columns, read), _ = src.extract_snapshot.call_args
    assert (stream, columns) == ("users", ["id", "name"])
    assert isinstance(read, ChangeRead) and read.checkpoint is None and read.key_columns == ["id"]
    src.extract.assert_not_called()
    src.extract_batches.assert_not_called()
    assert [c.args[1].count for c in dst.write_batch.call_args_list] == [2]
    assert [list(c.args[1]) for c in dst.write_staging.call_args_list] == [changed]
    assert dst.apply_changes.call_args.kwargs["full_snapshot"] is True
    assert run.checkpoint_data == {"version": 9}


def test_a_change_read_with_a_place_stays_on_records(session, tenant):
    src, dst = _batch_connectors([])
    pipeline, run = _following_changes(session, tenant, src)
    src.checkpoint.return_value = {"version": 9}
    dst.apply_changes.return_value = WriteResult(records_written=1, records_skipped=0)
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.SUCCEEDED,
            queued_at=datetime.now(timezone.utc) - timedelta(hours=1),
            checkpoint_data={"version": 4},
        )
    )
    session.commit()
    RunExecutor(session=session, registry=fake_registry(src, dst), worker_id="w0", batch_size=100).execute(run.id)
    session.refresh(run)

    assert run.status == RunStatus.SUCCEEDED, run.error_message
    src.extract_snapshot.assert_not_called()
    assert src.extract.call_args.args[1].checkpoint == {"version": 4}
    dst.write_batch.assert_not_called()


@pytest.mark.parametrize(
    "text, reads",
    [(None, frozenset({"postgres"})), ("postgres", frozenset()), ("postgres", frozenset({"another server's"}))],
)
def test_a_full_read_goes_by_records_when_the_two_share_no_text(session, tenant, mocker, text, reads):
    src, dst = _batch_connectors([_batch(1)])
    src.batch_text, dst.reads_text = text, reads
    run, _ = _run_to_success(session, tenant, mocker, src, dst)

    assert run.status == RunStatus.SUCCEEDED, run.error_message
    src.extract_batches.assert_not_called()
    dst.write_batch.assert_not_called()
    dst.write_staging.assert_called_once()


def test_a_read_that_stops_early_follows_changes_or_checks_a_key_stays_on_records():
    src, dst = _batch_connectors([])
    types = {"id": "integer"}
    following = IncrementalRead(cursor_column="updated_at", cursor_value="2024-01-01")

    assert _by_batches(src, dst, None, None, "users", types)
    assert _by_batches(src, dst, following, None, "users", types)
    assert _by_batches(src, dst, IncrementalRead(cursor_column="updated_at"), None, "users", types)
    assert not _by_batches(src, dst, dataclasses.replace(following, row_limit=10), None, "users", types)
    assert not _by_batches(src, dst, dataclasses.replace(following, parts=True), None, "users", types)
    assert not _by_batches(src, dst, ChangeRead(slot="s", key_columns=["id"]), None, "users", types)
    assert not _by_batches(src, dst, None, MagicMock(), "users", types)
    # A change read with no place reads every row: by batches where its source hands them over.
    src.snapshot_by_batches = True
    assert _by_batches(src, dst, ChangeRead(slot="s", key_columns=["id"]), None, "users", types)
    assert not _by_batches(src, dst, ChangeRead(slot="s", checkpoint={"version": 4}), None, "users", types)
    assert not _by_batches(src, dst, ChangeRead(slot="s", lsn="0/16B3748"), None, "users", types)
    assert not _by_batches(src, dst, ChangeRead(slot="s", parts=True), None, "users", types)
    assert not _by_batches(src, dst, ChangeRead(slot="s"), MagicMock(), "users", types)
    # A source whose early end falls between its batches (a folder's files) reads in parts by them.
    src.parts_by_batches = True
    assert _by_batches(src, dst, dataclasses.replace(following, parts=True), None, "users", types)
    assert not _by_batches(src, dst, dataclasses.replace(following, parts=True, row_limit=10), None, "users", types)


def test_a_read_stays_on_records_when_the_source_cant_hand_a_column_over():
    src, dst = _batch_connectors([])
    src.hands_over.side_effect = lambda stream, columns: "odd" not in columns

    assert _by_batches(src, dst, None, None, "users", {"id": "integer"})
    assert not _by_batches(src, dst, None, None, "users", {"id": "integer", "odd": "text"})
    dst.reads_column.assert_called_once_with("integer", "postgres")


def test_a_column_held_as_text_goes_by_batches_only_when_a_record_carries_that_text():
    src, dst = _batch_connectors([])
    dst.reads_column.side_effect = lambda kind, text: kind == "integer"
    dst.holds_as_text.side_effect = lambda kind: kind in ("mood", "stamp")
    src.carried_as_text.side_effect = lambda stream, columns: {"m"} & set(columns)

    assert _by_batches(src, dst, None, None, "users", {"id": "integer"})
    src.carried_as_text.assert_not_called()
    assert _by_batches(src, dst, None, None, "users", {"id": "integer", "m": "mood"})
    src.carried_as_text.assert_called_once_with("users", ["m"])
    # A record carries it as something Python made, which is what the rows loaded before hold.
    assert not _by_batches(src, dst, None, None, "users", {"id": "integer", "m": "mood", "s": "stamp"})
    # Neither declared as its type nor held as text: nothing says the two paths land it alike.
    assert not _by_batches(src, dst, None, None, "users", {"id": "integer", "x": "another"})


def _run_incremental_by_batches(session, tenant, batches, highest, watermark=None):
    pipeline, run, _, _ = _make_incremental_pipeline(session, tenant)
    if watermark is not None:
        _with_prior_watermark(session, tenant, pipeline, watermark)
    registry, src, dst = _inc_registry([], WriteResult(1, 0))
    src.batch_text = "postgres"
    src.extract_batches.return_value = iter(batches)
    src.highest_cursor.return_value = highest
    dst.reads_text = frozenset({"postgres"})
    dst.reads_column.return_value = True
    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0", batch_size=100).execute(run.id)
    session.refresh(run)
    return run, src


def test_an_incremental_read_by_batches_saves_the_highest_cursor_the_source_found(session, tenant):
    run, src = _run_incremental_by_batches(
        session,
        tenant,
        [_batch(1, 2), _batch(3)],
        datetime(2026, 1, 9, tzinfo=timezone.utc),
        "2026-01-05T00:00:00+00:00",
    )

    assert run.status == RunStatus.SUCCEEDED, run.error_message
    read = src.extract_batches.call_args.args[2]
    assert (read.cursor_column, read.cursor_value, read.inclusive) == ("updated_at", "2026-01-05T00:00:00+00:00", True)
    src.extract.assert_not_called()
    assert run.records_extracted == 3
    assert run.read_from == "2026-01-05T00:00:00+00:00"
    assert run.checkpoint_data["cursor_value"] == "2026-01-09T00:00:00+00:00"


def test_an_incremental_read_by_batches_that_found_no_cursor_keeps_its_watermark(session, tenant):
    run, _ = _run_incremental_by_batches(session, tenant, [], None, "2026-01-05T00:00:00+00:00")

    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert run.checkpoint_data["cursor_value"] == "2026-01-05T00:00:00+00:00"


def test_a_stop_between_batches_hands_the_run_back_with_nothing_merged(session, tenant):
    from ferryman.worker.signals import ShutdownFlag

    stop = ShutdownFlag()
    src, dst = _batch_connectors([])
    src.extract_batches.return_value = (stop.set() or batch for batch in [_batch(1), _batch(2)])
    pipeline, run, _, _ = _make_full_pipeline(session, tenant)
    RunExecutor(session=session, registry=fake_registry(src, dst), worker_id="batch-worker-0", shutdown=stop).execute(
        run.id
    )
    session.refresh(run)

    assert run.status == RunStatus.QUEUED
    dst.write_batch.assert_not_called()
    dst.merge_to_final.assert_not_called()
