import uuid
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
import sqlalchemy as sa
import pytest

from dataroute.scheduler.service import SchedulerService
from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.run_claim import RunClaim
from dataroute.db.models.source_config import SourceConfig
from dataroute.db.models.destination_config import DestinationConfig
from dataroute.enums import (
    RunStatus, ReadStrategy, WriteMode, DeleteStrategy,
    ScheduleType, PipelineStatus,
)


def _make_pipeline(session, tenant, schedule_type=ScheduleType.SLA_DRIVEN, name="sched-test"):
    sc = SourceConfig(id=uuid.uuid4(), tenant_id=tenant.id, name=f"s-{name}", connector="f", config={})
    dc = DestinationConfig(id=uuid.uuid4(), tenant_id=tenant.id, name=f"d-{name}", connector="f", config={})
    session.add_all([sc, dc])
    session.flush()
    p = Pipeline(
        id=uuid.uuid4(), tenant_id=tenant.id, name=name,
        source_config_id=sc.id, destination_config_id=dc.id,
        stream="tbl", read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["id"], write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=schedule_type,
        schedule_config={"sla_seconds": 3600, "min_interval_seconds": 60}
        if schedule_type == ScheduleType.SLA_DRIVEN else
        {"interval_seconds": 3600}
        if schedule_type == ScheduleType.FIXED_INTERVAL else None,
        status=PipelineStatus.ACTIVE,
    )
    session.add(p)
    session.commit()
    return p


def test_scheduler_queues_run_for_active_pipeline(session, tenant):
    pipeline = _make_pipeline(session, tenant)
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    svc.tick()

    run = session.scalar(
        sa.select(PipelineRun).where(PipelineRun.pipeline_id == pipeline.id)
    )
    assert run is not None
    assert run.status == RunStatus.QUEUED


def test_scheduler_does_not_double_queue(session, tenant):
    pipeline = _make_pipeline(session, tenant, name="no-double")
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    svc.tick()
    svc.tick()

    count = session.scalar(
        sa.select(sa.func.count()).select_from(PipelineRun)
        .where(PipelineRun.pipeline_id == pipeline.id)
    )
    assert count == 1


def test_scheduler_skips_manual_pipelines(session, tenant):
    pipeline = _make_pipeline(session, tenant, schedule_type=ScheduleType.MANUAL, name="manual-skip")
    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    svc.tick()

    count = session.scalar(
        sa.select(sa.func.count()).select_from(PipelineRun)
        .where(PipelineRun.pipeline_id == pipeline.id)
    )
    assert count == 0


def test_scheduler_retries_failed_run(session, tenant):
    # Use FIXED_INTERVAL so _enqueue_scheduled_runs skips this pipeline
    # (next run is now + 55min, in the future), leaving only _enqueue_retries to fire.
    pipeline = _make_pipeline(session, tenant, schedule_type=ScheduleType.FIXED_INTERVAL, name="retry-test")
    failed_run = PipelineRun(
        id=uuid.uuid4(), tenant_id=tenant.id, pipeline_id=pipeline.id,
        status=RunStatus.FAILED, attempt=1,
        queued_at=datetime.now(timezone.utc) - timedelta(hours=1),
        completed_at=datetime.now(timezone.utc) - timedelta(minutes=5),
    )
    session.add(failed_run)
    session.commit()

    svc = SchedulerService(session=session, stale_claim_threshold_seconds=600)
    svc.tick()

    retry_run = session.scalar(
        sa.select(PipelineRun)
        .where(
            PipelineRun.pipeline_id == pipeline.id,
            PipelineRun.status == RunStatus.QUEUED,
        )
    )
    assert retry_run is not None
    assert retry_run.attempt == 2
    queued_count = session.scalar(
        sa.select(sa.func.count()).select_from(PipelineRun)
        .where(PipelineRun.pipeline_id == pipeline.id, PipelineRun.status == RunStatus.QUEUED)
    )
    assert queued_count == 1


def test_scheduler_sweeps_stale_claims(session, tenant):
    pipeline = _make_pipeline(session, tenant, name="stale-sweep")
    run = PipelineRun(
        id=uuid.uuid4(), tenant_id=tenant.id, pipeline_id=pipeline.id,
        status=RunStatus.CLAIMED, queued_at=datetime.now(timezone.utc),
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
