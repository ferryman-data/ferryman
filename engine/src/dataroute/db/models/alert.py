import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from dataroute.db.base import Base


class AlertChannel(Base):
    # Where a tenant's alerts go: every pipeline of the tenant alerts every enabled channel.
    __tablename__ = "alert_channels"
    __table_args__ = (sa.UniqueConstraint("tenant_id", "name", name="uq_alert_channels_tenant_name"),)

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    # A webhook URL is a credential (whoever has a Slack hook URL can post to the channel), so
    # it lives encrypted in `secrets`; only its host is kept in the clear, to show.
    url_secret_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("secrets.id"), nullable=False
    )
    url_host: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    # "slack" posts {"text"} only; "json" posts the whole event.
    format: Mapped[str] = mapped_column(sa.String(20), nullable=False)
    enabled: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=True, server_default=sa.true())
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
    )


class AlertDelivery(Base):
    # The outbox: one row per alert per channel, written in the transaction that recorded what
    # it reports, and sent by the scheduler's dispatcher. Names are copied in, and nothing
    # references the pipeline or the channel, so the history outlives both, like the audit log.
    __tablename__ = "alert_deliveries"
    __table_args__ = (
        sa.Index("ix_alert_deliveries_tenant_created", "tenant_id", "created_at"),
        # The dispatcher's poll: pending deliveries that are due.
        sa.Index(
            "ix_alert_deliveries_pending",
            "next_attempt_at",
            postgresql_where=sa.text("status = 'pending'"),
            sqlite_where=sa.text("status = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False
    )
    channel_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    channel_name: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    pipeline_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    pipeline_name: Mapped[str | None] = mapped_column(sa.String(255), nullable=True)
    event: Mapped[str] = mapped_column(sa.String(30), nullable=False)
    payload: Mapped[dict] = mapped_column(sa.JSON, nullable=False)
    # pending, sent or failed.
    status: Mapped[str] = mapped_column(sa.String(20), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    last_error: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
    )
    sent_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
