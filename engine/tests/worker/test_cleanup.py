import uuid
from datetime import datetime, timedelta, timezone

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
        claimed_at=datetime.now(timezone.utc) - timedelta(seconds=120),
    )
    session.add(claim)
    session.commit()

    startup_cleanup(session, worker_id="batch-worker-0", grace_seconds=60)

    remaining = session.scalar(
        sa.select(sa.func.count()).select_from(RunClaim).where(RunClaim.worker_id == "batch-worker-0")
    )
    assert remaining == 0


def test_startup_cleanup_resets_own_runs_to_queued(session, tenant, source_config, dest_config):
    p = _make_pipeline(session, tenant, source_config, dest_config, name="cleanup-test-2")
    r = _make_run(session, p, status=RunStatus.RUNNING)
    session.commit()

    startup_cleanup(session, worker_id="batch-worker-0", grace_seconds=60)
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

    startup_cleanup(session, worker_id="batch-worker-0", grace_seconds=60)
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

    startup_cleanup(session, worker_id="batch-worker-0", grace_seconds=60)
    session.refresh(r)

    assert r.status == RunStatus.RUNNING  # untouched


def test_startup_cleanup_counts_the_interrupted_run_as_an_attempt(session, tenant, source_config, dest_config):
    p = _make_pipeline(session, tenant, source_config, dest_config, name="cleanup-attempts")
    r = _make_run(session, p, status=RunStatus.RUNNING)
    session.commit()
    startup_cleanup(session, worker_id="batch-worker-0", grace_seconds=60)
    session.refresh(r)
    assert (r.status, r.attempt) == (RunStatus.QUEUED, 2)


def test_startup_cleanup_fails_a_run_out_of_retries(session, tenant, source_config, dest_config):
    p = _make_pipeline(session, tenant, source_config, dest_config, name="cleanup-exhausted")
    r = _make_run(session, p, status=RunStatus.RUNNING)
    r.attempt = p.max_retries + 1
    session.commit()
    startup_cleanup(session, worker_id="batch-worker-0", grace_seconds=60)
    session.refresh(r)
    assert r.status == RunStatus.FAILED


def test_startup_cleanup_leaves_a_live_sibling_with_the_same_worker_id_alone(
    session, tenant, source_config, dest_config
):
    # worker_id defaults to the hostname, which two worker processes on one host share. A
    # restarting one deleted the other's claim and re-queued its run mid-merge (spending an
    # attempt and revoking its token). A live worker's claim is fresh: its heartbeat refreshes it.
    p = _make_pipeline(session, tenant, source_config, dest_config, name="cleanup-sibling")
    r = _make_run(session, p, status=RunStatus.RUNNING)
    token = r.claim_token
    session.add(RunClaim(run_id=r.id, worker_id="batch-worker-0", claimed_at=datetime.now(timezone.utc)))
    session.commit()

    startup_cleanup(session, worker_id="batch-worker-0", grace_seconds=60)
    session.refresh(r)

    assert (r.status, r.attempt, r.claim_token) == (RunStatus.RUNNING, 1, token)
    assert session.get(RunClaim, r.id) is not None


def test_startup_cleanup_requeues_a_run_whose_claim_went_stale(session, tenant, source_config, dest_config):
    # The case the cleanup exists for: the previous process with this worker_id died, its
    # heartbeat stopped, and its claim aged past the grace period.
    p = _make_pipeline(session, tenant, source_config, dest_config, name="cleanup-dead")
    r = _make_run(session, p, status=RunStatus.RUNNING)
    session.add(RunClaim(
        run_id=r.id, worker_id="batch-worker-0",
        claimed_at=datetime.now(timezone.utc) - timedelta(seconds=300),
    ))
    session.commit()

    startup_cleanup(session, worker_id="batch-worker-0", grace_seconds=60)
    session.refresh(r)

    assert (r.status, r.attempt, r.claim_token) == (RunStatus.QUEUED, 2, None)
    assert session.get(RunClaim, r.id) is None
