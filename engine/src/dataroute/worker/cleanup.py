import sqlalchemy as sa
from sqlalchemy.orm import Session

from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.run_claim import RunClaim
from dataroute.enums import ACTIVE_RUN_STATUSES, RunStatus


def startup_cleanup(session: Session, worker_id: str) -> None:
    """
    On pod start, release any stale claims and reset any non-terminal runs
    that this worker previously owned. Called before entering the claim loop.
    """
    session.execute(
        sa.delete(RunClaim).where(RunClaim.worker_id == worker_id)
    )

    stale_runs = session.scalars(
        sa.select(PipelineRun).where(
            PipelineRun.worker_id == worker_id,
            PipelineRun.status.in_(list(ACTIVE_RUN_STATUSES)),
        )
    ).all()

    for run in stale_runs:
        run.status = RunStatus.QUEUED
        run.worker_id = None
        run.claim_token = None
        session.execute(
            sa.update(Pipeline)
            .where(Pipeline.id == run.pipeline_id, Pipeline.active_run_id == run.id)
            .values(active_run_id=None)
        )

    session.commit()
