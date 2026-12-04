import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ferryman.db.base import Base
from ferryman.enums import JobRunStatus, JobStatus, JobStepKind, RunStatus, ScheduleType

DEFAULT_STEP_RETRY_DELAY_SECONDS = 60


class Job(Base):
    # Steps run in a set order (#213): each starts when the one before it has succeeded, or, for
    # a step marked with_previous, together with it.
    __tablename__ = "jobs"
    __table_args__ = (sa.UniqueConstraint("tenant_id", "name", name="uix_job_tenant_name"),)

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False)
    name: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    # FIXED_INTERVAL, TIME_OF_DAY or MANUAL, with a pipeline's schedule_config for each. Never
    # SLA_DRIVEN: a job has no single read whose age an SLA could measure.
    schedule_type: Mapped[ScheduleType] = mapped_column(
        sa.Enum(ScheduleType, name="schedule_type", native_enum=False, length=50),
        nullable=False,
    )
    schedule_config: Mapped[dict | None] = mapped_column(sa.JSON, nullable=True)
    # As a pipeline's: when a TIME_OF_DAY schedule was last set, by the database's clock.
    schedule_since: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    status: Mapped[JobStatus] = mapped_column(
        sa.Enum(JobStatus, name="job_status", native_enum=False, length=50),
        nullable=False,
        default=JobStatus.ACTIVE,
        server_default=JobStatus.ACTIVE.value,
    )
    # The parameters its SQL steps may name as {{ params.name }} (#582), in the order its author
    # gave them: each {"name", "type" (enums.ParameterType), "default"}, the default as its one
    # text (parameters.canonical) or null. NULL: none.
    parameters: Mapped[list | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    # When its open failure alert was raised: set once per incident, cleared with a recovery
    # alert by the next run that succeeds (jobs._finish). NULL is "no open alert".
    alert_failure_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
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


class JobStep(Base):
    __tablename__ = "job_steps"
    __table_args__ = (
        sa.UniqueConstraint("job_id", "position", name="uix_job_step_position"),
        # A pipeline is a step of one job at most, once: two jobs would each promise an order
        # and compete for its one active run.
        sa.Index(
            "uix_job_step_pipeline",
            "pipeline_id",
            unique=True,
            postgresql_where=sa.text("pipeline_id IS NOT NULL"),
            sqlite_where=sa.text("pipeline_id IS NOT NULL"),
        ),
        sa.Index("ix_job_steps_connection", "connection_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("jobs.id"), nullable=False)
    position: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    kind: Mapped[JobStepKind] = mapped_column(
        sa.Enum(JobStepKind, name="job_step_kind", native_enum=False, length=50),
        nullable=False,
    )
    # Whether it starts together with the step before it rather than after it: steps joined
    # this way are a group, which runs side by side and is done when every one of them is. Never
    # true on a job's first step.
    with_previous: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=False, server_default=sa.false())
    # A PIPELINE step's pipeline.
    pipeline_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, sa.ForeignKey("pipelines.id"), nullable=True)
    # A SQL step: its name, the destination connection it runs on and the SQL it sends.
    name: Mapped[str | None] = mapped_column(sa.String(255), nullable=True)
    connection_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, sa.ForeignKey("connections.id"), nullable=True)
    statement: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    # A SQL step is retried only when its author says running it twice is safe, by giving it
    # retries: no key dedups what free SQL writes. A PIPELINE step's retries are its pipeline's.
    max_retries: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0, server_default="0")
    retry_delay_seconds: Mapped[int] = mapped_column(
        sa.Integer,
        nullable=False,
        default=DEFAULT_STEP_RETRY_DELAY_SECONDS,
        server_default=str(DEFAULT_STEP_RETRY_DELAY_SECONDS),
    )


_RUNNING = sa.text(f"status = '{JobRunStatus.RUNNING.value}'")


class JobRun(Base):
    __tablename__ = "job_runs"
    __table_args__ = (
        # One run per scheduled slot, as a pipeline's runs.
        sa.Index(
            "uix_job_run_scheduled",
            "job_id",
            "scheduled_for",
            unique=True,
            postgresql_where=sa.text("scheduled_for IS NOT NULL"),
        ),
        # One run of a job at a time; also what the scheduler's pass over running job runs reads.
        sa.Index("uix_job_runs_one_running", "job_id", unique=True, postgresql_where=_RUNNING, sqlite_where=_RUNNING),
        sa.Index("ix_job_runs_job_queued", "job_id", "queued_at"),
        sa.Index("ix_job_runs_queued_at", "queued_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False)
    job_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("jobs.id"), nullable=False)
    status: Mapped[JobRunStatus] = mapped_column(
        sa.Enum(JobRunStatus, name="job_run_status", native_enum=False, length=50),
        nullable=False,
    )
    # The job's steps as they were when this run was queued, in order: an edit to the job changes
    # the next run, never one under way, and the history shows what ran. Each is {"kind",
    # "pipeline_id", "pipeline_name"} or {"kind", "name", "connection_id", "connection_name",
    # "statement", "max_retries", "retry_delay_seconds"}, with "with_previous" true on a step
    # that runs beside the one before it (absent on a run queued before steps could).
    steps: Mapped[list] = mapped_column(sa.JSON, nullable=False)
    # The index in `steps` of the step it is on, the first of its group when steps run side by
    # side (jobs.group_at); len(steps) once every step has succeeded.
    position: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0, server_default="0")
    # Where it began: 0, or the first step of the group a person had it start from (a run from a
    # step, a retry of a run that failed there). The steps before it were never this run's.
    start_position: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0, server_default="0")
    # The steps of the group it began at that it leaves out, as indexes in `steps`: those that
    # had succeeded in the run it retries. NULL: none.
    skipped: Mapped[list | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    # The job run it retries from the step that one stopped at. No FK: retention takes the two
    # apart. NULL on every other run.
    retry_of: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    # The job's parameters as this run was queued with them (#582): {name: {"type", "value"}},
    # each at its default or at what the run was given, so an edit of the job changes the next
    # run. NULL: the job had none.
    parameters: Mapped[dict | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    # What each step that has finished produced, by its index in `steps` as text, for the SQL
    # steps after it to name (parameters.PIPELINE_FIELDS, SQL_FIELDS). Written by jobs.advance as
    # a group ends, and never read from the steps' own runs afterwards, which retention may take.
    # A retry begins with those of the steps it leaves out, copied from the run it retries.
    outputs: Mapped[dict | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    scheduled_for: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    queued_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
    )
    completed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    error_message: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    # How each step of the group it ended on came out, by its index in `steps` as text: its latest
    # attempt's status, or with no attempt how the run read it (NOT_RUN for one held and never
    # started). What the API shows for those steps, whatever retention has left of their attempts.
    # NULL on a run that succeeded, one a person canceled, and one that ended before this was kept.
    ended_steps: Mapped[dict | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    # Since when it has waited, without a break, on something only a person can end: a step's
    # pipeline paused, or a connection a step acts through paused or disabled. NULL while it
    # waits on nothing of the kind. Set and cleared by jobs.advance alone.
    waiting_since: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    # When that wait's alert was raised: once per wait, cleared with waiting_since.
    waiting_alert_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)


_SQL_QUEUED = sa.text(f"status = '{RunStatus.QUEUED.value}'")
_SQL_RUNNING = sa.text(f"status = '{RunStatus.RUNNING.value}'")


class SqlStepRun(Base):
    # One attempt at a job run's SQL step, claimed and run by a worker. A PIPELINE step's attempts
    # are pipeline_runs carrying the job run's id.
    __tablename__ = "sql_step_runs"
    __table_args__ = (
        sa.UniqueConstraint("job_run_id", "position", "attempt", name="uix_sql_step_run_attempt"),
        # The worker's claim poll, and the stale sweep.
        sa.Index("ix_sql_step_runs_queued", "queued_at", postgresql_where=_SQL_QUEUED, sqlite_where=_SQL_QUEUED),
        sa.Index("ix_sql_step_runs_running", "heartbeat_at", postgresql_where=_SQL_RUNNING, sqlite_where=_SQL_RUNNING),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False)
    job_run_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("job_runs.id"), nullable=False)
    position: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    attempt: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=1, server_default="1")
    # The connection it runs on, for the claim's "is it held" test. No FK: the history outlives
    # the connection, as the job run's copy of the step does.
    connection_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, nullable=False)
    status: Mapped[RunStatus] = mapped_column(
        sa.Enum(RunStatus, name="run_status", native_enum=False, length=50),
        nullable=False,
    )
    worker_id: Mapped[str | None] = mapped_column(sa.String(255), nullable=True)
    # The `processes` row of the worker that made the claim, as a pipeline run's.
    process_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    # Fresh per claim; every write of its worker is conditioned on it, as a pipeline run's.
    claim_token: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    # Refreshed by its worker while RUNNING: one silent past the stale-claim threshold has lost
    # its worker (sql_steps.fail_stale).
    heartbeat_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    # A retry's backoff: not claimed before it. NULL: at once.
    scheduled_for: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    queued_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
    )
    started_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    # What the database reported for the last statement; NULL when it reports none.
    rows_affected: Mapped[int | None] = mapped_column(sa.BigInteger, nullable=True)
    error_message: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    # The value of each parameter its text names, as this attempt sent it (#582): {key: {"type",
    # "value"}}, by the parameter's spelling (parameters.Reference.key). NULL: its text named none,
    # or it ended before it had them.
    parameters: Mapped[dict | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
