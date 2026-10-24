import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from dataroute.db.base import Base


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        sa.Index("ix_audit_events_tenant_created", "tenant_id", "created_at"),
        # The retention purge: events created before a cutoff, across every tenant.
        sa.Index("ix_audit_events_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False
    )
    # No foreign keys to the actor or the target, and names are copied in: the history has to
    # outlive both, and "who deleted this?" is asked exactly when the row is gone.
    actor_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    # "user" (actor_name is the email) or "api_key" (actor_name is the key's name).
    actor_kind: Mapped[str] = mapped_column(
        sa.String(20), nullable=False, default="user", server_default="user"
    )
    actor_name: Mapped[str] = mapped_column(sa.String(320), nullable=False)
    action: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    target_type: Mapped[str] = mapped_column(sa.String(50), nullable=False)
    target_id: Mapped[str | None] = mapped_column(sa.String(64), nullable=True)
    target_name: Mapped[str | None] = mapped_column(sa.String(320), nullable=True)
    detail: Mapped[dict | None] = mapped_column(sa.JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
    )
