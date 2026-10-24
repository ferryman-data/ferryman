from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session, aliased

from dataroute.db.models.alert import AlertDelivery
from dataroute.db.models.audit import AuditEvent
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.enums import TERMINAL_RUN_STATUSES

PURGE_BATCH = 1000


def _newer(other, *also):
    return sa.exists().where(
        other.pipeline_id == PipelineRun.pipeline_id,
        sa.or_(
            other.queued_at > PipelineRun.queued_at,
            sa.and_(other.queued_at == PipelineRun.queued_at, other.id > PipelineRun.id),
        ),
        *also,
    )


def purge_runs(session: Session, cutoff: datetime, limit: int = PURGE_BATCH) -> int:
    # Kept whatever their age: a pipeline's latest run, which the scheduler, the retry rule and
    # "Last run" read, and its latest run holding checkpoint_data, which is where the next run
    # takes its watermark or CDC position (executor._load_checkpoint, same order and test).
    # Purging that one would turn an incremental pipeline's next run into a full reload and a
    # CDC pipeline's into a re-snapshot, silently.
    later = aliased(PipelineRun)
    later_checkpoint = aliased(PipelineRun)
    ids = session.scalars(
        sa.select(PipelineRun.id)
        .where(
            PipelineRun.queued_at < cutoff,
            PipelineRun.status.in_(list(TERMINAL_RUN_STATUSES)),
            _newer(later),
            sa.or_(
                PipelineRun.checkpoint_data.is_(None),
                _newer(later_checkpoint, later_checkpoint.checkpoint_data.is_not(None)),
            ),
        )
        .limit(limit)
    ).all()
    if ids:
        session.execute(
            sa.delete(PipelineRun)
            .where(PipelineRun.id.in_(ids))
            .execution_options(synchronize_session=False)
        )
    session.commit()
    return len(ids)


def purge_audit(session: Session, cutoff: datetime, limit: int = PURGE_BATCH) -> int:
    ids = session.scalars(
        sa.select(AuditEvent.id).where(AuditEvent.created_at < cutoff).limit(limit)
    ).all()
    if ids:
        session.execute(
            sa.delete(AuditEvent)
            .where(AuditEvent.id.in_(ids))
            .execution_options(synchronize_session=False)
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
            sa.delete(AlertDelivery)
            .where(AlertDelivery.id.in_(ids))
            .execution_options(synchronize_session=False)
        )
    session.commit()
    return len(ids)
