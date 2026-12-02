import uuid
from collections.abc import Iterable
from datetime import datetime, timezone

from sqlalchemy import and_ as sa_and
from sqlalchemy import delete, select, update
from sqlalchemy import or_ as sa_or
from sqlalchemy.orm import Session

from ferryman.alerts import record_run_finished
from ferryman.connection_state import run_is_held
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.enums import CancelCause, RunStatus


def cancel_queued(
    db: Session,
    pipeline_ids: Iterable[uuid.UUID],
    reason: str,
    *,
    cause: CancelCause,
    waiting_only: bool,
    held_only: bool = False,
) -> list[uuid.UUID]:
    # `cause` is kept on each run canceled: a job run whose step it was reads it, never the
    # reason's words, to tell an attempt still owed from one that was replaced (jobs._pipeline_step).
    # Cancels, in the caller's transaction, the runs the scheduler queued for these pipelines that
    # no worker has claimed: a retry waiting out its backoff, the next part of a capped read, a
    # scheduled run. A manual run (scheduled_for NULL) is one only when a connection holds it
    # (below). waiting_only keeps it to those
    # not yet due, which no worker can claim: what a delete, an edit, a restart, a move or Run now
    # replaces (#126); a pipeline's pause takes every one the scheduler queued (#127). Guarded on QUEUED, so a run claimed
    # meanwhile is left to the caller's "run in progress" check.
    now = datetime.now(timezone.utc)
    conditions = [PipelineRun.pipeline_id.in_(list(pipeline_ids)), PipelineRun.status == RunStatus.QUEUED]
    scheduled = PipelineRun.scheduled_for.is_not(None)
    if held_only:
        # Only what a paused or disabled connection holds, for a delete's first step: its other
        # queued runs go in its last, under the pipeline's lock.
        conditions.append(run_is_held())
    elif waiting_only:
        # And a run a paused or disabled connection holds, due or not, asked for by hand or not
        # (#484): no worker can claim it either, and counted as a run in progress it would stop a
        # held connection being pointed somewhere else, which is what it was paused for.
        conditions.append(sa_or(sa_and(scheduled, PipelineRun.scheduled_for > now), run_is_held()))
    else:
        # And a job run's step (#213), which has no slot: a paused pipeline holds its step, so
        # the attempt is canceled as owed (CancelCause.PAUSE) and queued again on a resume.
        conditions.append(sa_or(scheduled, PipelineRun.job_run_id.is_not(None)))
    ids = list(db.scalars(select(PipelineRun.id).where(*conditions)))
    if not ids:
        return []
    canceled = list(
        db.scalars(
            update(PipelineRun)
            .where(PipelineRun.id.in_(ids), PipelineRun.status == RunStatus.QUEUED)
            .values(
                status=RunStatus.CANCELED,
                completed_at=now,
                error_message=reason,
                cancel_cause=cause,
                claim_token=None,
                worker_id=None,
            )
            .returning(PipelineRun.id)
            .execution_options(synchronize_session=False)
        )
    )
    if canceled:
        db.execute(delete(RunClaim).where(RunClaim.run_id.in_(canceled)))
    for run_id in canceled:
        record_run_finished(db, run_id)
    return canceled
