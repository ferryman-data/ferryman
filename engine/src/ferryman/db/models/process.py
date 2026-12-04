import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ferryman.db.base import Base
from ferryman.enums import ProcessRole


class Process(Base):
    # One scheduler or worker process that is running, or stopped without saying so: each writes
    # its own row on a heartbeat (`processes.ProcessBeat`) and deletes it on a clean stop. It
    # belongs to the deployment, not to a tenant, and holds nothing of a pipeline or a run: what a
    # worker is doing is read from the runs it has claimed.
    __tablename__ = "processes"

    # Made when the process starts: a restart is another row, so `started_at` never moves.
    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    role: Mapped[ProcessRole] = mapped_column(
        sa.Enum(ProcessRole, name="process_role", native_enum=False, length=50),
        nullable=False,
    )
    # A worker's `worker_id`, which its claimed runs carry; a scheduler's host name.
    name: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    version: Mapped[str] = mapped_column(sa.String(50), nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
    )
    # The database's clock, as `started_at` is: the API compares it with that clock, never its own.
    last_seen_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
    )
    # What the process says of itself, as of that beat: `memory_bytes` and `cpu_percent`
    # (`processes.Usage`), and a scheduler's `last_tick_at`, `tick_seconds` and `tick_errors`.
    # Never None: an object always.
    state: Mapped[dict] = mapped_column(sa.JSON, nullable=False, default=dict)

    __table_args__ = (sa.Index("ix_processes_last_seen_at", "last_seen_at"),)
