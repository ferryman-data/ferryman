from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ferryman.checkpoints import holds_checkpoint
from ferryman.db.models.alert import AlertDelivery
from ferryman.db.models.audit import AuditEvent
from ferryman.db.models.job import Job, JobRun, SqlStepRun
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.schema_change import SchemaChangeEvent
from ferryman.enums import TERMINAL_JOB_RUN_STATUSES, TERMINAL_RUN_STATUSES, JobRunStatus, RunStatus
from ferryman.latest import latest_of_each
from ferryman.run_limits import holding

PURGE_BATCH = 1000


def _protected_runs():
    # Kept whatever their age, three runs of each pipeline: its latest, which the scheduler, the
    # retry rule and "Last run" read; its latest successful one, whose read its SLA is measured
    # from (alerts._check_one_sla: without it a pipeline alerts as if it had never run); and its
    # latest holding checkpoint_data, which is where the next run takes its watermark or CDC
    # position (executor._load_checkpoint, same order and test, since the pipeline last moved).
    # Purging that one would turn an incremental pipeline's next run into a full reload and a
    # CDC pipeline's into a re-snapshot, silently. Three index probes per pipeline; asking of
    # every old run whether a newer one existed hashed the whole table per batch (25 s and
    # more a batch at 3 million runs).
    def newest(*also):
        return latest_of_each(PipelineRun, PipelineRun.pipeline_id, Pipeline, *also)

    return sa.union_all(
        sa.select(newest().label("id")).select_from(Pipeline),
        sa.select(newest(PipelineRun.status == RunStatus.SUCCEEDED).label("id")).select_from(Pipeline),
        sa.select(newest(*holds_checkpoint(Pipeline.moved_at)).label("id")).select_from(Pipeline),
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
        # What a run changed in its table stays (the pipeline's schema history), without its run.
        session.execute(
            sa.update(SchemaChangeEvent)
            .where(SchemaChangeEvent.run_id.in_(ids))
            .values(run_id=None)
            .execution_options(synchronize_session=False)
        )
        session.execute(
            sa.delete(PipelineRun).where(PipelineRun.id.in_(ids)).execution_options(synchronize_session=False)
        )
    session.commit()
    return len(ids)


def purge_job_runs(session: Session, cutoff: datetime, limit: int = PURGE_BATCH) -> int:
    # A job's old runs, with the attempts at their SQL steps. Kept whatever their age: each job's
    # latest run, which its schedule and "Last run" read, and one a pipeline's run still names as
    # the job run it was a step of, which goes once purge_runs has taken that run.
    newest = latest_of_each(JobRun, JobRun.job_id, Job)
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
