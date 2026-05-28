import uuid
from datetime import datetime, timezone
from typing import Optional

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from dataroute.db.base import Base
from dataroute.enums import (
    DeleteStrategy,
    PipelineStatus,
    ReadStrategy,
    ScheduleType,
    WriteMode,
)


class Pipeline(Base):
    __tablename__ = "pipelines"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(sa.Text, nullable=True)
    source_config_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("source_configs.id"), nullable=False
    )
    destination_config_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("destination_configs.id"), nullable=False
    )
    stream: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    read_strategy: Mapped[ReadStrategy] = mapped_column(
        sa.Enum(ReadStrategy, name="read_strategy"), nullable=False
    )
    primary_key_columns: Mapped[list] = mapped_column(sa.JSON, nullable=False)
    write_mode: Mapped[WriteMode] = mapped_column(
        sa.Enum(WriteMode, name="write_mode"), nullable=False
    )
    delete_strategy: Mapped[DeleteStrategy] = mapped_column(
        sa.Enum(DeleteStrategy, name="delete_strategy"), nullable=False
    )
    schedule_type: Mapped[ScheduleType] = mapped_column(
        sa.Enum(ScheduleType, name="schedule_type"), nullable=False
    )
    schedule_config: Mapped[Optional[dict]] = mapped_column(sa.JSON, nullable=True)
    max_retries: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=3)
    retry_delay_seconds: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=60)
    status: Mapped[PipelineStatus] = mapped_column(
        sa.Enum(PipelineStatus, name="pipeline_status"), nullable=False
    )
    # No FK constraint — circular dependency with pipeline_runs.
    # Application enforces atomicity via UPDATE WHERE active_run_id IS NULL.
    active_run_id: Mapped[Optional[uuid.UUID]] = mapped_column(sa.Uuid, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "name", name="uix_pipeline_tenant_name"),
    )
