import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ferryman.db.base import Base


class SchemaChangeEvent(Base):
    # What one run changed in its pipeline's destination table, kept apart from the run so the
    # retention purge doesn't take it: the purge clears run_id and leaves the row.
    __tablename__ = "schema_change_events"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False)
    pipeline_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("pipelines.id"), nullable=False)
    # NULL once the run is deleted.
    run_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, sa.ForeignKey("pipeline_runs.id"), nullable=True)
    changed_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
    )
    # The run's own schema_changes items, never empty.
    changes: Mapped[list] = mapped_column(sa.JSON, nullable=False)

    __table_args__ = (
        # A pipeline's history, newest first.
        sa.Index("ix_schema_change_events_pipeline", "pipeline_id", "changed_at"),
        # The retention purge clears the link of the runs it deletes.
        sa.Index(
            "ix_schema_change_events_run",
            "run_id",
            postgresql_where=sa.text("run_id IS NOT NULL"),
            sqlite_where=sa.text("run_id IS NOT NULL"),
        ),
    )
