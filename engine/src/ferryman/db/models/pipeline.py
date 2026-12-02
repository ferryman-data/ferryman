import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ferryman.db.base import Base
from ferryman.enums import (
    DeleteStrategy,
    PipelineStatus,
    ReadStrategy,
    ScheduleType,
    TypeChangePolicy,
    WriteMode,
)

DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_DELAY_SECONDS = 60


class Pipeline(Base):
    __tablename__ = "pipelines"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False)
    name: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    source_config_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("connections.id"), nullable=False)
    destination_config_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("connections.id"), nullable=False)
    stream: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    read_strategy: Mapped[ReadStrategy] = mapped_column(
        sa.Enum(ReadStrategy, name="read_strategy", native_enum=False, length=50),
        nullable=False,
    )
    primary_key_columns: Mapped[list] = mapped_column(sa.JSON, nullable=False)
    # The record that somebody accepted this key though the source can't prove it unique (#580):
    # {"kind" (enums.UnverifiedKey), "columns", "by", "at"}. It covers those columns alone
    # (validation.accepted_key). NULL when nobody has.
    unverified_key: Mapped[dict | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    read_config: Mapped[dict | None] = mapped_column(sa.JSON, nullable=True)
    target_config: Mapped[dict | None] = mapped_column(sa.JSON, nullable=True)
    write_mode: Mapped[WriteMode] = mapped_column(
        sa.Enum(WriteMode, name="write_mode", native_enum=False, length=50),
        nullable=False,
    )
    delete_strategy: Mapped[DeleteStrategy] = mapped_column(
        sa.Enum(DeleteStrategy, name="delete_strategy", native_enum=False, length=50),
        nullable=False,
    )
    type_change: Mapped[TypeChangePolicy] = mapped_column(
        sa.Enum(TypeChangePolicy, name="type_change_policy", native_enum=False, length=50),
        nullable=False,
        default=TypeChangePolicy.STOP,
        server_default=TypeChangePolicy.STOP.value,
    )
    # The destination's columns the source no longer has, as the latest run to prepare the
    # destination found them (its own kept columns aside). NULL when there are none.
    columns_not_in_source: Mapped[list | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    # The lineage columns the pipeline writes to its table (#451): "run_id" (`_run_id`) and
    # "first_seen_at" (`_first_seen_at`), each opt-in. NULL when it writes neither.
    lineage_columns: Mapped[list | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    # Ferryman's own columns the table has that the pipeline doesn't write (a lineage column turned
    # off, `_deleted_at` once it stops soft-deleting), as its latest run to prepare the destination
    # found them: kept, never dropped. NULL when there are none.
    columns_not_written: Mapped[list | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    # Columns the destination holds less of than the source has (#264): a time's digits cut, a
    # numeric rounded. `data_loss_acknowledged` is every one someone accepted, each a data_loss
    # entry with who (`by`) and when (`at`), saved with the create, edit or acknowledgement that
    # accepted it; `data_loss_unacknowledged` is what the latest run to prepare the destination found
    # that none of them names. NULL when there are none.
    data_loss_acknowledged: Mapped[list | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    data_loss_unacknowledged: Mapped[list | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    schedule_type: Mapped[ScheduleType] = mapped_column(
        sa.Enum(ScheduleType, name="schedule_type", native_enum=False, length=50),
        nullable=False,
    )
    schedule_config: Mapped[dict | None] = mapped_column(sa.JSON, nullable=True)
    # When a TIME_OF_DAY schedule was last set (an edit to the type or its config, by the
    # database's clock, as a run's queued_at is): only set times after it are run, so a time
    # added for earlier today waits for tomorrow (scheduler.evaluator). NULL: never edited.
    schedule_since: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    # How often a failed run is retried, and the wait before the first retry, which doubles
    # with each attempt (scheduler.evaluator.upcoming_run).
    max_retries: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=DEFAULT_MAX_RETRIES, server_default=str(DEFAULT_MAX_RETRIES)
    )
    retry_delay_seconds: Mapped[int] = mapped_column(
        sa.Integer,
        nullable=False,
        default=DEFAULT_RETRY_DELAY_SECONDS,
        server_default=str(DEFAULT_RETRY_DELAY_SECONDS),
    )
    # How long one run may take before it is stopped and failed; NULL = the deployment's
    # FERRYMAN_RUN_TIMEOUT_SECONDS, so changing that setting moves every pipeline left on it.
    run_timeout_seconds: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    # INCREMENTAL only: the most rows one run reads. A run that reaches it merges what it read
    # and leaves where it stopped in its checkpoint ("resume"); the scheduler queues the next run
    # at once, which carries on from there. NULL: no cap.
    max_rows_per_run: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    # While capped runs are part-way through what there is to read: {"rows": read so far,
    # "since": when the pass began}. Committed with each run's SUCCEEDED, and cleared by the run
    # that reads to the end. none_as_null, so clearing it leaves SQL NULL.
    backfill: Mapped[dict | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    # When this pipeline's open alerts were raised (ferryman/alerts.py): a run that failed for
    # good, and its SLA missed. Set once per incident, so a pipeline that keeps failing alerts
    # once; cleared, with a recovery alert, when it recovers. NULL is "no open alert".
    alert_failure_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    alert_sla_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    # When it last began to be both ACTIVE and SLA_DRIVEN (a resume, an enable, a switch to SLA_DRIVEN):
    # the SLA is measured from the later of this and its last successful read, so a pipeline back
    # from a long pause isn't late the moment it returns (#252). NULL: never since it was made.
    sla_since: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    # Where the next run reads from instead of the last successful run's checkpoint, set from the
    # UI ("Restart from…"): {"from": "start"}, or {"from": "run", "run_id", "cursor_column",
    # "cursor_value", "completed_at"} to rewind an incremental read. It stays until a run
    # succeeds (retries keep using it); that run clears it, guarded on restart_id, so a restart
    # set again while the run was going isn't cleared by it.
    # none_as_null: clearing it must leave SQL NULL; a plain sa.JSON stores None as JSON null,
    # which IS NOT NULL.
    restart_from: Mapped[dict | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    restart_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    # When a connection edit last moved where it reads or writes (#161): runs queued before it read
    # from or wrote to the old place, so no checkpoint of theirs is read again
    # (checkpoints.since_move).
    moved_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    status: Mapped[PipelineStatus] = mapped_column(
        sa.Enum(PipelineStatus, name="pipeline_status", native_enum=False, length=50),
        nullable=False,
    )
    # No FK constraint — circular dependency with pipeline_runs.
    # Nothing sets, clears or reads this. One active run per pipeline is enforced by the partial
    # unique index uix_pipeline_runs_one_active on pipeline_runs.
    active_run_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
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

    __table_args__ = (sa.UniqueConstraint("tenant_id", "name", name="uix_pipeline_tenant_name"),)
