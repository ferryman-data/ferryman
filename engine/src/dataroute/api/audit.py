import logging
import uuid

from sqlalchemy import select

from dataroute.db.models.audit import AuditEvent

log = logging.getLogger(__name__)


def _insert(db, user, action, target_type, target_id, target_name, detail):
    db.add(
        AuditEvent(
            tenant_id=user.tenant_id,
            actor_id=user.id,
            actor_email=user.email,
            action=action,
            target_type=target_type,
            target_id=str(target_id) if target_id is not None else None,
            target_name=target_name,
            detail=detail,
        )
    )
    db.commit()


def record(db, user, action, target_type, target_id=None, target_name=None, detail=None) -> None:
    # Called by the route after the action has succeeded and committed, so it cannot share
    # that transaction: a crash between the two loses the event. A failure here is logged and
    # swallowed because the action already happened and failing the request would not undo it.
    try:
        _insert(db, user, action, target_type, target_id, target_name, detail)
    except Exception:
        db.rollback()
        log.exception("audit event %s on %s %s was not recorded", action, target_type, target_id)


def changed_fields(body) -> dict:
    # Names only: an update carries passwords, and the log is readable by more people than
    # the secret store.
    return {"fields": sorted(body.model_dump(exclude_unset=True))}


def list_events(db, tenant_id: uuid.UUID, limit: int, offset: int, action: str | None):
    query = select(AuditEvent).where(AuditEvent.tenant_id == tenant_id)
    if action:
        query = query.where(AuditEvent.action.startswith(action, autoescape=True))
    query = query.order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
    return list(db.scalars(query.limit(limit).offset(offset)))
