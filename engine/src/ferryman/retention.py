from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ferryman.checkpoints import since_move
from ferryman.db.models.alert import AlertDelivery
from ferryman.db.models.audit import AuditEvent
from ferryman.db.models.job import Job, JobRun, SqlStepRun
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.enums import TERMINAL_JOB_RUN_STATUSES, TERMINAL_RUN_STATUSES, JobRunStatus
from ferryman.run_limits import holding

PURGE_BATCH = 1000


def _protected_runs():
    # Kept whatever their age: each pipeline's latest run, which the scheduler, the retry rule
    # and "Last run" read, and its latest run holding checkpoint_data, which is where the next
    # run takes its watermark or CDC position (executor._load_checkpoint, same order and test,
    # since the pipeline last moved).
    # Purging that one would turn an incremental pipeline's next run into a full reload and a
    # CDC pipeline's into a re-snapshot, silently. Two index probes per pipeline; asking of
    # every old run whether a newer one existed hashed the whole table per batch (25 s and
    # more a batch at 3 million runs).
    def newest(*also):
        return (
            sa.select(PipelineRun.id)
            .where(PipelineRun.pipeline_id == Pipeline.id, *also)
            .order_by(PipelineRun.queued_at.desc(), PipelineRun.id.desc())
            .limit(1)
            .correlate(Pipeline)
            .scalar_subquery()
        )

    return sa.union_all(
        sa.select(newest().label("id")).select_from(Pipeline),
        sa.select(
            newest(PipelineRun.checkpoint_data.is_not(None), since_move(Pipeline.moved_at)).label("id")
        ).select_from(Pipeline),
    ).subquery()


def purge_runs(session: Session, cutoff: datetime, limit: int = PURGE_BATCH) -> int:
    protected = _protected_runs()
    ids = session.scalars(
        sa.select(PipelineRun.id)
        .where(
            PipelineRun.queued_at < cutoff,
            PipelineRun.status.in_(list(TERMINAL_RUN_STATUSES)),
            ~sa.exists().where(protected.c.id == PipelineRun.id),
            # A step's attempt is what its job run reads each tick (jobs.advance): gone while the
            # job run is still going, the step would be queued again from its first attempt.
            ~sa.exists().where(JobRun.id == PipelineRun.job_run_id, JobRun.status == JobRunStatus.RUNNING),
            # Ended, and its worker not yet let go: the row is what keeps another run off its
            # connections.
            sa.or_(PipelineRun.releasing_until.is_(None), ~holding()),
        )
        .limit(limit)
    ).all()
    if ids:
        session.execute(
            sa.delete(PipelineRun).where(PipelineRun.id.in_(ids)).execution_options(synchronize_session=False)
        )
    session.commit()
    return len(ids)


def purge_job_runs(session: Session, cutoff: datetime, limit: int = PURGE_BATCH) -> int:
    # A job's old runs, with the attempts at their SQL steps. Kept whatever their age: each job's
    # latest run, which its schedule and "Last run" read, and one a pipeline's run still names as
    # the job run it was a step of, which goes once purge_runs has taken that run.
    newest = (
        sa.select(JobRun.id)
        .where(JobRun.job_id == Job.id)
        .order_by(JobRun.queued_at.desc(), JobRun.id.desc())
        .limit(1)
        .correlate(Job)
        .scalar_subquery()
    )
    latest = sa.select(newest.label("id")).select_from(Job).subquery()
    ids = session.scalars(
        sa.select(JobRun.id)
        .where(
            JobRun.queued_at < cutoff,
            JobRun.status.in_(list(TERMINAL_JOB_RUN_STATUSES)),
            ~sa.exists().where(latest.c.id == JobRun.id),
            ~sa.exists().where(PipelineRun.job_run_id == JobRun.id),
        )
        .limit(limit)
    ).all()
    if ids:
        session.execute(
            sa.delete(SqlStepRun).where(SqlStepRun.job_run_id.in_(ids)).execution_options(synchronize_session=False)
        )
        session.execute(sa.delete(JobRun).where(JobRun.id.in_(ids)).execution_options(synchronize_session=False))
    session.commit()
    return len(ids)


def purge_audit(session: Session, cutoff: datetime, limit: int = PURGE_BATCH) -> int:
    ids = session.scalars(sa.select(AuditEvent.id).where(AuditEvent.created_at < cutoff).limit(limit)).all()
    if ids:
        session.execute(
            sa.delete(AuditEvent).where(AuditEvent.id.in_(ids)).execution_options(synchronize_session=False)
        )
    session.commit()
    return len(ids)


def purge_deliveries(session: Session, cutoff: datetime, limit: int = PURGE_BATCH) -> int:
    # Pending ones are kept however old: the dispatcher still owes them a send.
    ids = session.scalars(
        sa.select(AlertDelivery.id)
        .where(AlertDelivery.created_at < cutoff, AlertDelivery.status != "pending")
        .limit(limit)
    ).all()
    if ids:
        session.execute(
            sa.delete(AlertDelivery).where(AlertDelivery.id.in_(ids)).execution_options(synchronize_session=False)
        )
    session.commit()
    return len(ids)
