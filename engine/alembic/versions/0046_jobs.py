"""Jobs: pipelines and SQL steps run in a set order

A job is an ordered list of steps with a schedule of its own (#213). A step runs a pipeline, or
SQL on a destination connection (#431). A job run keeps a copy of the steps it was queued with; a
pipeline step's attempts are pipeline_runs carrying its id (job_run_id), a SQL step's are
sql_step_runs.

Revision ID: 0046
Revises: 0045
Create Date: 2026-11-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0046"
down_revision = "0045"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("schedule_type", sa.String(length=50), nullable=False),
        sa.Column("schedule_config", sa.JSON(), nullable=True),
        sa.Column("schedule_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=50), nullable=False, server_default="ACTIVE"),
        sa.Column("alert_failure_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "name", name="uix_job_tenant_name"),
    )
    op.create_table(
        "job_steps",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("jobs.id"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=50), nullable=False),
        sa.Column("pipeline_id", sa.Uuid(), sa.ForeignKey("pipelines.id"), nullable=True),
        sa.Column("name", sa.String(255), nullable=True),
        sa.Column("connection_id", sa.Uuid(), sa.ForeignKey("connections.id"), nullable=True),
        sa.Column("statement", sa.Text(), nullable=True),
        sa.Column("max_retries", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("retry_delay_seconds", sa.Integer(), nullable=False, server_default="60"),
        sa.UniqueConstraint("job_id", "position", name="uix_job_step_position"),
    )
    op.create_index(
        "uix_job_step_pipeline",
        "job_steps",
        ["pipeline_id"],
        unique=True,
        postgresql_where=sa.text("pipeline_id IS NOT NULL"),
    )
    op.create_index("ix_job_steps_connection", "job_steps", ["connection_id"])
    op.create_table(
        "job_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("jobs.id"), nullable=False),
        sa.Column("status", sa.String(length=50), nullable=False),
        sa.Column("steps", sa.JSON(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=True),
        sa.Column("queued_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
    )
    op.create_index(
        "uix_job_run_scheduled",
        "job_runs",
        ["job_id", "scheduled_for"],
        unique=True,
        postgresql_where=sa.text("scheduled_for IS NOT NULL"),
    )
    op.create_index(
        "uix_job_runs_one_running",
        "job_runs",
        ["job_id"],
        unique=True,
        postgresql_where=sa.text("status = 'RUNNING'"),
    )
    op.create_index("ix_job_runs_job_queued", "job_runs", ["job_id", "queued_at"])
    op.create_index("ix_job_runs_queued_at", "job_runs", ["queued_at"])
    op.create_table(
        "sql_step_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("job_run_id", sa.Uuid(), sa.ForeignKey("job_runs.id"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=50), nullable=False),
        sa.Column("worker_id", sa.String(255), nullable=True),
        sa.Column("claim_token", sa.Uuid(), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=True),
        sa.Column("queued_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rows_affected", sa.BigInteger(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.UniqueConstraint("job_run_id", "position", "attempt", name="uix_sql_step_run_attempt"),
    )
    op.create_index(
        "ix_sql_step_runs_queued",
        "sql_step_runs",
        ["queued_at"],
        postgresql_where=sa.text("status = 'QUEUED'"),
    )
    op.create_index(
        "ix_sql_step_runs_running",
        "sql_step_runs",
        ["heartbeat_at"],
        postgresql_where=sa.text("status = 'RUNNING'"),
    )
    op.add_column("pipeline_runs", sa.Column("job_run_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_pipeline_runs_job_run", "pipeline_runs", "job_runs", ["job_run_id"], ["id"])
    op.create_index(
        "ix_pipeline_runs_job_run",
        "pipeline_runs",
        ["job_run_id", "pipeline_id", "queued_at"],
        postgresql_where=sa.text("job_run_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_pipeline_runs_job_run", table_name="pipeline_runs")
    op.drop_constraint("fk_pipeline_runs_job_run", "pipeline_runs", type_="foreignkey")
    op.drop_column("pipeline_runs", "job_run_id")
    op.drop_table("sql_step_runs")
    op.drop_table("job_runs")
    op.drop_table("job_steps")
    op.drop_table("jobs")
