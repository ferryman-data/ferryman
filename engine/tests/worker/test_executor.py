import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa

from datetime import timedelta

from dataroute.worker.executor import RunExecutor, staging_table_name
from dataroute.connectors.base import SourceSchema, WriteResult
from dataroute.enums import (
    RunStatus, ReadStrategy, WriteMode, DeleteStrategy,
    ScheduleType, PipelineStatus,
)
from dataroute.records import Record
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.run_claim import RunClaim
from dataroute.db.models.source_config import SourceConfig
from dataroute.db.models.destination_config import DestinationConfig


def _make_full_pipeline(session, tenant):
    sc = SourceConfig(
        id=uuid.uuid4(), tenant_id=tenant.id, name="src",
        connector="fake", config={"host": "localhost"},
    )
    dc = DestinationConfig(
        id=uuid.uuid4(), tenant_id=tenant.id, name="dst",
        connector="fake", config={"host": "localhost"},
    )
    session.add_all([sc, dc])
    session.flush()

    p = Pipeline(
        id=uuid.uuid4(), tenant_id=tenant.id, name="exec-test",
        source_config_id=sc.id, destination_config_id=dc.id,
        stream="users", read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["id"], write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.SOFT_DELETE,
        schedule_type=ScheduleType.MANUAL, status=PipelineStatus.ACTIVE,
    )
    session.add(p)
    session.flush()

    run = PipelineRun(
        id=uuid.uuid4(), tenant_id=tenant.id, pipeline_id=p.id,
        status=RunStatus.CLAIMED, queued_at=datetime.now(timezone.utc),
        worker_id="batch-worker-0",
    )
    session.add(run)
    session.commit()

    claim = RunClaim(run_id=run.id, worker_id="batch-worker-0")
    session.add(claim)
    session.commit()
    return p, run, sc, dc


def _make_fake_source(records=None):
    src = MagicMock()
    src.discover.return_value = SourceSchema(
        stream="users", columns={"id": "integer", "name": "varchar"}
    )
    src.extract.return_value = iter(records or [
        Record(
            stream="users", data={"id": 1, "name": "Alice"},
            extracted_at=datetime.now(timezone.utc),
            record_key="k1", content_hash="h1",
        ),
    ])
    return src


def test_executor_succeeds(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)

    fake_src = _make_fake_source()
    fake_dst = MagicMock()
    fake_dst.merge_to_final.return_value = WriteResult(
        records_written=1, records_skipped=0, bytes_written=100
    )

    registry = MagicMock()
    registry.get_source.return_value = fake_src
    registry.get_destination.return_value = fake_dst

    executor = RunExecutor(
        session=session, registry=registry,
        worker_id="batch-worker-0", batch_size=100,
    )
    executor.execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED
    assert run.records_extracted == 1
    assert run.records_written == 1
    assert run.completed_at is not None

    session.refresh(pipeline)
    assert pipeline.active_run_id is None

    claim = session.scalar(sa.select(RunClaim).where(RunClaim.run_id == run.id))
    assert claim is None


def test_executor_fails_on_source_error(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)

    fake_src = MagicMock()
    fake_src.discover.return_value = SourceSchema(
        stream="users", columns={"id": "integer"}
    )
    fake_src.extract.side_effect = RuntimeError("connection refused")

    registry = MagicMock()
    registry.get_source.return_value = fake_src
    registry.get_destination.return_value = MagicMock()

    executor = RunExecutor(
        session=session, registry=registry,
        worker_id="batch-worker-0", batch_size=100,
    )
    executor.execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.FAILED
    assert "connection refused" in run.error_message
    assert run.completed_at is not None

    session.refresh(pipeline)
    assert pipeline.active_run_id is None

    claim = session.scalar(sa.select(RunClaim).where(RunClaim.run_id == run.id))
    assert claim is None


def test_staging_table_name_is_deterministic_and_dash_free():
    pid = uuid.UUID("12345678-1234-1234-1234-1234567890ab")
    name = staging_table_name(pid)
    assert name == "_dr_staging_123456781234123412341234567890ab"
    assert "-" not in name
    assert staging_table_name(str(pid)) == name


def test_executor_heartbeats_claim_during_extraction(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)

    claim = session.get(RunClaim, run.id)
    stale = datetime.now(timezone.utc) - timedelta(seconds=700)
    claim.claimed_at = stale
    session.commit()

    captured = []

    def capture_write(staging_table, records):
        list(records)
        c = session.get(RunClaim, run.id)
        captured.append(c.claimed_at)

    fake_dst = MagicMock()
    fake_dst.write_staging.side_effect = capture_write
    fake_dst.merge_to_final.return_value = WriteResult(2, 0, 100)

    records = [
        Record(
            stream="users", data={"id": i, "name": f"User{i}"},
            extracted_at=datetime.now(timezone.utc),
            record_key=f"k{i}", content_hash=f"h{i}",
        )
        for i in range(1, 3)
    ]
    fake_src = _make_fake_source(records=records)

    registry = MagicMock()
    registry.get_source.return_value = fake_src
    registry.get_destination.return_value = fake_dst

    executor = RunExecutor(
        session=session, registry=registry,
        worker_id="batch-worker-0", batch_size=1,
    )
    executor.execute(run.id)

    assert captured, "write_staging must have been called"
    refreshed = captured[0]
    if refreshed.tzinfo is None:
        refreshed = refreshed.replace(tzinfo=timezone.utc)
    assert refreshed > stale, "claim heartbeat must refresh claimed_at during extraction"


def test_executor_fails_on_unknown_connector(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)

    registry = MagicMock()
    registry.get_source.side_effect = KeyError("Source connector not found: fake")

    executor = RunExecutor(
        session=session, registry=registry,
        worker_id="batch-worker-0", batch_size=100,
    )
    executor.execute(run.id)  # must not raise

    session.refresh(run)
    assert run.status == RunStatus.FAILED
    assert run.error_message
    assert run.completed_at is not None

    claim = session.scalar(sa.select(RunClaim).where(RunClaim.run_id == run.id))
    assert claim is None


def test_executor_fails_when_pipeline_missing(session, tenant):
    run = PipelineRun(
        id=uuid.uuid4(), tenant_id=tenant.id, pipeline_id=uuid.uuid4(),
        status=RunStatus.CLAIMED, queued_at=datetime.now(timezone.utc),
        worker_id="batch-worker-0",
    )
    session.add(run)
    session.commit()
    claim = RunClaim(run_id=run.id, worker_id="batch-worker-0")
    session.add(claim)
    session.commit()

    registry = MagicMock()
    executor = RunExecutor(
        session=session, registry=registry,
        worker_id="batch-worker-0", batch_size=100,
    )
    executor.execute(run.id)  # must not raise

    session.refresh(run)
    assert run.status == RunStatus.FAILED
    assert run.error_message

    claim = session.get(RunClaim, run.id)
    assert claim is None


def test_executor_computes_hashes_in_flight(session, tenant):
    """Verify record_key and content_hash are computed in the executor, not passed through."""
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)

    # Source returns a record with placeholder hashes
    raw_record = Record(
        stream="users", data={"id": 1, "name": "Alice"},
        extracted_at=datetime.now(timezone.utc),
        record_key="PLACEHOLDER_KEY",
        content_hash="PLACEHOLDER_HASH",
    )
    fake_src = _make_fake_source(records=[raw_record])
    fake_dst = MagicMock()
    fake_dst.merge_to_final.return_value = WriteResult(1, 0, 100)

    registry = MagicMock()
    registry.get_source.return_value = fake_src
    registry.get_destination.return_value = fake_dst

    executor = RunExecutor(
        session=session, registry=registry,
        worker_id="batch-worker-0", batch_size=100,
    )
    executor.execute(run.id)

    # Verify write_staging was called with a record that has a real hash, not the placeholder
    calls = fake_dst.write_staging.call_args_list
    assert len(calls) == 1
    written_records = list(calls[0].args[1])
    assert len(written_records) == 1
    assert written_records[0].record_key != "PLACEHOLDER_KEY"
    assert written_records[0].content_hash != "PLACEHOLDER_HASH"


def test_executor_batches_large_extraction(session, tenant):
    pipeline, run, sc, dc = _make_full_pipeline(session, tenant)

    # 3 records with batch_size=2 — exercises the full-batch path
    records = [
        Record(
            stream="users", data={"id": i, "name": f"User{i}"},
            extracted_at=datetime.now(timezone.utc),
            record_key=f"k{i}", content_hash=f"h{i}",
        )
        for i in range(1, 4)
    ]
    fake_src = _make_fake_source(records=records)
    fake_dst = MagicMock()
    fake_dst.merge_to_final.return_value = WriteResult(3, 0, 300)

    registry = MagicMock()
    registry.get_source.return_value = fake_src
    registry.get_destination.return_value = fake_dst

    executor = RunExecutor(
        session=session, registry=registry,
        worker_id="batch-worker-0", batch_size=2,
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
