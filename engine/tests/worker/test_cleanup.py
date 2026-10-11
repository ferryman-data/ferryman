import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
import pytest

from dataroute.worker.cleanup import startup_cleanup
from dataroute.db.models.run_claim import RunClaim
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.enums import RunStatus
from tests.test_db_models import _make_pipeline


def _make_run(session, pipeline, status=RunStatus.RUNNING):
    r = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=pipeline.tenant_id,
        pipeline_id=pipeline.id,
        status=status,
        queued_at=datetime.now(timezone.utc),
        worker_id="batch-worker-0",
        claim_token=uuid.uuid4(),
    )
    session.add(r)
    session.flush()
    return r


def test_startup_cleanup_deletes_own_claim(session, tenant, source_config, dest_config):
    p = _make_pipeline(session, tenant, source_config, dest_config, name="cleanup-test-1")
    r = _make_run(session, p)
    claim = RunClaim(
        run_id=r.id,
        worker_id="batch-worker-0",
        claimed_at=datetime.now(timezone.utc),
    )
    session.add(claim)
    session.commit()

    startup_cleanup(session, worker_id="batch-worker-0")

    remaining = session.scalar(
        sa.select(sa.func.count()).select_from(RunClaim).where(RunClaim.worker_id == "batch-worker-0")
    )
    assert remaining == 0


def test_startup_cleanup_resets_own_runs_to_queued(session, tenant, source_config, dest_config):
    p = _make_pipeline(session, tenant, source_config, dest_config, name="cleanup-test-2")
    r = _make_run(session, p, status=RunStatus.RUNNING)
    session.commit()

    startup_cleanup(session, worker_id="batch-worker-0")
    session.refresh(r)

    assert r.status == RunStatus.QUEUED
    assert r.worker_id is None
    assert r.claim_token is None


def test_startup_cleanup_clears_active_run_id(session, tenant, source_config, dest_config):
    from dataroute.db.models.pipeline import Pipeline
    import sqlalchemy as sa

    p = _make_pipeline(session, tenant, source_config, dest_config, name="cleanup-test-4")
    r = _make_run(session, p, status=RunStatus.RUNNING)
    # Set pipeline.active_run_id to simulate a claimed+running state
    session.execute(
        sa.update(Pipeline)
        .where(Pipeline.id == p.id)
        .values(active_run_id=r.id)
    )
    session.commit()

    startup_cleanup(session, worker_id="batch-worker-0")
    session.refresh(p)

    assert p.active_run_id is None


def test_startup_cleanup_does_not_touch_other_workers(session, tenant, source_config, dest_config):
    p = _make_pipeline(session, tenant, source_config, dest_config, name="cleanup-test-3")
    r = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=p.tenant_id,
        pipeline_id=p.id,
        status=RunStatus.RUNNING,
        queued_at=datetime.now(timezone.utc),
        worker_id="batch-worker-1",
    )
    session.add(r)
    session.commit()

    startup_cleanup(session, worker_id="batch-worker-0")
    session.refresh(r)

    assert r.status == RunStatus.RUNNING  # untouched


def test_startup_cleanup_counts_the_interrupted_run_as_an_attempt(session, tenant, source_config, dest_config):
    p = _make_pipeline(session, tenant, source_config, dest_config, name="cleanup-attempts")
    r = _make_run(session, p, status=RunStatus.RUNNING)
    session.commit()
    startup_cleanup(session, worker_id="batch-worker-0")
    session.refresh(r)
    assert (r.status, r.attempt) == (RunStatus.QUEUED, 2)


def test_startup_cleanup_fails_a_run_out_of_retries(session, tenant, source_config, dest_config):
    p = _make_pipeline(session, tenant, source_config, dest_config, name="cleanup-exhausted")
    r = _make_run(session, p, status=RunStatus.RUNNING)
    r.attempt = p.max_retries + 1
    session.commit()
    startup_cleanup(session, worker_id="batch-worker-0")
    session.refresh(r)
    assert r.status == RunStatus.FAILED
