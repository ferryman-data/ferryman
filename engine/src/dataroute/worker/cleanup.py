from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.run_claim import RunClaim
from dataroute.enums import ACTIVE_RUN_STATUSES, RunStatus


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
                f"The worker stopped responding during this run (attempt {run.attempt}); "
                f"retries are exhausted."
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
    if reclaimed.rowcount:
        session.execute(
            sa.update(Pipeline)
            .where(Pipeline.id == run.pipeline_id, Pipeline.active_run_id == run.id)
            .values(active_run_id=None)
        )


def startup_cleanup(session: Session, worker_id: str) -> None:
    # On pod start: release this worker's stale claims and reclaim the runs it owned.
    session.execute(sa.delete(RunClaim).where(RunClaim.worker_id == worker_id))
    stale_runs = session.scalars(
        sa.select(PipelineRun).where(
            PipelineRun.worker_id == worker_id,
            PipelineRun.status.in_(list(ACTIVE_RUN_STATUSES)),
        )
    ).all()
    for run in stale_runs:
        reclaim_run(session, run)
    session.commit()
