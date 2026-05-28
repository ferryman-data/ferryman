import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from dataroute.worker.executor import RunExecutor
from dataroute.connectors.base import SourceSchema, WriteResult
from dataroute.enums import (
    RunStatus, ReadStrategy, WriteMode, DeleteStrategy,
    ScheduleType, PipelineStatus,
)
from dataroute.records import Record
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.pipeline import Pipeline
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
