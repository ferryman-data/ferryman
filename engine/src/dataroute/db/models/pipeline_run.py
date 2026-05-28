import uuid
from datetime import datetime, timezone
from typing import Optional

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from dataroute.db.base import Base
from dataroute.enums import RunStatus


class PipelineRun(Base):
    __tablename__ = "pipeline_runs"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False
    )
    pipeline_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("pipelines.id"), nullable=False
    )
    status: Mapped[RunStatus] = mapped_column(
        sa.Enum(RunStatus, name="run_status"), nullable=False
    )
    worker_id: Mapped[Optional[str]] = mapped_column(sa.String(255), nullable=True)
    attempt: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=1)
    scheduled_for: Mapped[Optional[datetime]] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    queued_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    started_at: Mapped[Optional[datetime]] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    staged_at: Mapped[Optional[datetime]] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[Optional[datetime]] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    records_extracted: Mapped[int] = mapped_column(sa.BigInteger, nullable=False, default=0)
    records_written: Mapped[int] = mapped_column(sa.BigInteger, nullable=False, default=0)
    records_skipped: Mapped[int] = mapped_column(sa.BigInteger, nullable=False, default=0)
    error_message: Mapped[Optional[str]] = mapped_column(sa.Text, nullable=True)
    checkpoint_data: Mapped[Optional[dict]] = mapped_column(sa.JSON, nullable=True)

    __table_args__ = (
        # Partial unique index: prevents duplicate scheduled runs per pipeline.
        # PostgreSQL: partial (WHERE scheduled_for IS NOT NULL).
        # SQLite: regular unique index (minor behavioral difference in tests for NULL rows).
        sa.Index(
            "uix_pipeline_run_scheduled",
            "pipeline_id",
            "scheduled_for",
            unique=True,
            postgresql_where=sa.text("scheduled_for IS NOT NULL"),
        ),
    )
