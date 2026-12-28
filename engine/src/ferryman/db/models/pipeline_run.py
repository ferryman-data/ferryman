import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ferryman.db.base import Base
from ferryman.enums import ACTIVE_RUN_STATUSES, HELD_RUN_STATUSES, CancelCause, RunStatus

_ACTIVE = sa.text("status IN (" + ", ".join(f"'{s.value}'" for s in sorted(ACTIVE_RUN_STATUSES)) + ")")
_HELD = sa.text("status IN (" + ", ".join(f"'{s.value}'" for s in sorted(HELD_RUN_STATUSES)) + ")")


class PipelineRun(Base):
    __tablename__ = "pipeline_runs"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False)
    pipeline_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("pipelines.id"), nullable=False)
    status: Mapped[RunStatus] = mapped_column(
        sa.Enum(RunStatus, name="run_status", native_enum=False, length=50),
        nullable=False,
    )
    worker_id: Mapped[str | None] = mapped_column(sa.String(255), nullable=True)
    # The `processes` row of the worker that made the claim, written with every claim and never
    # cleared: it is read only for a run a worker holds (the Processes page), to tell two workers
    # sharing one worker_id apart. No foreign key: the row goes when its process stops.
    process_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    # Fresh per claim; every executor write is conditioned on it. worker_id can't fence: it
    # defaults to the hostname, which two workers on one host share.
    claim_token: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    attempt: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=1, server_default="1")
    scheduled_for: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    queued_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
    )
    # When a worker last took the run, written with the claim: where its wait for a worker ends.
    # started_at comes later, once the run has connected and prepared the destination's table.
    # NULL on a run no worker has taken, and on runs from before migration 0060.
    claimed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    staged_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    # Of the time before staged_at: what the run spent getting rows from the source, and what it
    # spent writing them to staging. Connecting and preparing the destination's table are in
    # neither. NULL until a run has staged, and on runs from before migration 0060.
    read_seconds: Mapped[float | None] = mapped_column(sa.Float, nullable=True)
    stage_seconds: Mapped[float | None] = mapped_column(sa.Float, nullable=True)
    # Set on a run canceled, or expired at its time limit, while a worker held it: until then, or
    # until its worker has closed its connectors and cleared this, it still counts against its
    # connections' limits (run_limits). NULL on every other run.
    releasing_until: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    # The claim that was ended, set with it: only that execution's teardown clears the hold. A run
    # taken back and claimed again is another claim's, whatever an earlier worker still unwinding
    # thinks.
    releasing_token: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    records_extracted: Mapped[int] = mapped_column(sa.BigInteger, nullable=False, default=0, server_default="0")
    records_written: Mapped[int] = mapped_column(sa.BigInteger, nullable=False, default=0, server_default="0")
    records_skipped: Mapped[int] = mapped_column(sa.BigInteger, nullable=False, default=0, server_default="0")
    # NULL on runs from before migration 0015 and while a run is still in flight.
    records_inserted: Mapped[int | None] = mapped_column(sa.BigInteger, nullable=True)
    records_updated: Mapped[int | None] = mapped_column(sa.BigInteger, nullable=True)
    records_deleted: Mapped[int | None] = mapped_column(sa.BigInteger, nullable=True)
    error_message: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    checkpoint_data: Mapped[dict | None] = mapped_column(sa.JSON, nullable=True)
    # The watermark an INCREMENTAL run read from, as its checkpoint would hold it: what a job's
    # later step names as watermark_before (#582). NULL: it read from the beginning, or is no
    # INCREMENTAL run, or has not read yet.
    read_from: Mapped[object | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    # What preparing the destination changed in its table, as {column, change, from, to} items
    # (connectors.base.SchemaChanges); NULL when it changed nothing.
    schema_changes: Mapped[list | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    # What the source said of the stream's size as the run read it (BaseSource.source_stats: a
    # Cosmos DB container's documents, size and partitions); NULL when it said nothing.
    source_stats: Mapped[dict | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    # The job run this run is a step of (#213): queued, retried and canceled by that job run
    # (ferryman/jobs.py), never by the pipeline's own schedule. NULL on every other run.
    job_run_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, sa.ForeignKey("job_runs.id"), nullable=True)
    # It was a step of a job deleted since, which took its job_run_id with it: still no run the
    # pipeline's own rule retries or follows with the next part (evaluator.a_jobs_step).
    job_deleted: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=False, server_default=sa.false())
    # What canceled it while it was queued, when that was no person's cancel (CancelCause). NULL on
    # every other run, one a person canceled included.
    cancel_cause: Mapped[CancelCause | None] = mapped_column(
        sa.Enum(CancelCause, name="cancel_cause", native_enum=False, length=50), nullable=True
    )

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
        # One active run per pipeline. Staging is per pipeline, so two runs at once corrupt
        # each other, and the "no active run" checks in the API and scheduler race. Partial
        # on both dialects: terminal runs are history.
        sa.Index(
            "uix_pipeline_runs_one_active",
            "pipeline_id",
            unique=True,
            postgresql_where=_ACTIVE,
            sqlite_where=_ACTIVE,
        ),
        # The worker's claim poll: QUEUED runs, oldest first, every few seconds per worker.
        sa.Index(
            "ix_pipeline_runs_queued",
            "queued_at",
            postgresql_where=sa.text("status = 'QUEUED'"),
            sqlite_where=sa.text("status = 'QUEUED'"),
        ),
        # Paginated listings filter by tenant (or pipeline) and order by queued_at desc.
        sa.Index("ix_pipeline_runs_tenant_queued", "tenant_id", "queued_at"),
        sa.Index("ix_pipeline_runs_pipeline_queued", "pipeline_id", "queued_at"),
        # The retention purge: runs queued before a cutoff, across every tenant.
        sa.Index("ix_pipeline_runs_queued_at", "queued_at"),
        # A pipeline's latest run holding a checkpoint: what the next run resumes from
        # (executor._load_checkpoint) and what the retention purge keeps. Without it, a
        # pipeline with no checkpoints was scanned end to end for one.
        sa.Index(
            "ix_pipeline_runs_checkpoint",
            "pipeline_id",
            "queued_at",
            postgresql_where=sa.text("checkpoint_data IS NOT NULL"),
            sqlite_where=sa.text("checkpoint_data IS NOT NULL"),
        ),
        # A pipeline's latest successful run: what the SLA check asks once a minute for each
        # SLA pipeline (alerts._check_one_sla). Without it, a pipeline that keeps failing had
        # every one of its runs walked to find none.
        sa.Index(
            "ix_pipeline_runs_succeeded",
            "pipeline_id",
            "queued_at",
            postgresql_where=sa.text("status = 'SUCCEEDED'"),
            sqlite_where=sa.text("status = 'SUCCEEDED'"),
        ),
        # The runs workers hold, a handful at any time: what a connection's limit counts on every
        # claim poll (run_limits), without walking a pipeline's history.
        sa.Index(
            "ix_pipeline_runs_held",
            "pipeline_id",
            postgresql_where=_HELD,
            sqlite_where=_HELD,
        ),
        # A job run's step: its runs of one pipeline, latest first (jobs.advance).
        sa.Index(
            "ix_pipeline_runs_job_run",
            "job_run_id",
            "pipeline_id",
            "queued_at",
            postgresql_where=sa.text("job_run_id IS NOT NULL"),
            sqlite_where=sa.text("job_run_id IS NOT NULL"),
        ),
        # The runs still letting go of their place, fewer still: counted with the held ones.
        sa.Index(
            "ix_pipeline_runs_releasing",
            "pipeline_id",
            postgresql_where=sa.text("releasing_until IS NOT NULL"),
            sqlite_where=sa.text("releasing_until IS NOT NULL"),
        ),
    )
