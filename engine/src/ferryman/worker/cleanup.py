from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ferryman.alerts import record_run_finished
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.db.session import rows_changed
from ferryman.enums import ACTIVE_RUN_STATUSES, RunStatus


def reclaim_run(session: Session, run: PipelineRun) -> None:
    # A run whose worker vanished (crash, OOM, SIGKILL) goes back to the queue, and that
    # counts as an attempt: a run that kills its worker every time used to be re-queued
    # forever. Out of retries, it ends FAILED, which the scheduler won't retry either.
    # Guarded on the claim token and an active status, so an owner that just committed a
    # terminal status wins; clearing the token revokes that owner's fenced writes.
    pipeline = session.get(Pipeline, run.pipeline_id)
    if pipeline is None or run.attempt > pipeline.max_retries:
        values = {
            "status": RunStatus.FAILED,
            "completed_at": datetime.now(timezone.utc),
            "error_message": (
                f"The worker stopped responding during this run (attempt {run.attempt}); retries are exhausted."
            ),
        }
    else:
        values = {"status": RunStatus.QUEUED, "attempt": run.attempt + 1}
    reclaimed = session.execute(
        sa.update(PipelineRun)
        .where(
            PipelineRun.id == run.id,
            PipelineRun.claim_token == run.claim_token,
            PipelineRun.status.in_(list(ACTIVE_RUN_STATUSES)),
        )
        .values(worker_id=None, claim_token=None, **values)
        .execution_options(synchronize_session=False)
    )
    if rows_changed(reclaimed) and values["status"] == RunStatus.FAILED:
        record_run_finished(session, run.id)


def _owned_by(worker_id: str) -> sa.ColumnElement[bool]:
    return sa.and_(PipelineRun.worker_id == worker_id, PipelineRun.status.in_(list(ACTIVE_RUN_STATUSES)))


def startup_cleanup(session: Session, worker_id: str, grace_seconds: float) -> None:
    # On pod start: release this worker's stale claims and reclaim the runs it owned. Only
    # claims older than grace_seconds count as stale: worker_id defaults to the hostname, so
    # a second worker process on the same host shares it, and its live run (claim refreshed
    # by the heartbeat) must not be taken. The id alone can't tell a dead predecessor from a
    # live sibling; the heartbeat can. A predecessor that died within the grace period is
    # left to the stale-claim sweep.
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=grace_seconds)
    stale_claims = sa.select(RunClaim.run_id).where(RunClaim.worker_id == worker_id, RunClaim.claimed_at < cutoff)
    # Runs, then claims, as every writer of both takes them, and the runs in id order.
    session.scalars(
        sa.select(PipelineRun.id)
        .where(sa.or_(PipelineRun.id.in_(stale_claims), _owned_by(worker_id)))
        .order_by(PipelineRun.id)
        .with_for_update()
    ).all()
    session.execute(sa.delete(RunClaim).where(RunClaim.worker_id == worker_id, RunClaim.claimed_at < cutoff))
    fresh_claim = sa.exists().where(RunClaim.run_id == PipelineRun.id, RunClaim.claimed_at >= cutoff)
    stale_runs = session.scalars(
        sa.select(PipelineRun).where(
            _owned_by(worker_id),
            ~fresh_claim,
        )
    ).all()
    for run in stale_runs:
        reclaim_run(session, run)
    session.commit()
