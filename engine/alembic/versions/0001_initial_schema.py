"""Initial schema

Revision ID: 0001
Revises:
Create Date: 2026-05-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tenants",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "source_configs",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("tenant_id", sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("connector", sa.String(100), nullable=False),
        sa.Column("config", sa.JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "destination_configs",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("tenant_id", sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("connector", sa.String(100), nullable=False),
        sa.Column("config", sa.JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "pipelines",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("tenant_id", sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("description", sa.Text, nullable=True),
        sa.Column("source_config_id", sa.Uuid, sa.ForeignKey("source_configs.id"), nullable=False),
        sa.Column("destination_config_id", sa.Uuid, sa.ForeignKey("destination_configs.id"), nullable=False),
        sa.Column("stream", sa.String(255), nullable=False),
        sa.Column("read_strategy", sa.String(50), nullable=False),
        sa.Column("primary_key_columns", sa.JSON, nullable=False),
        sa.Column("write_mode", sa.String(50), nullable=False),
        sa.Column("delete_strategy", sa.String(50), nullable=False),
        sa.Column("schedule_type", sa.String(50), nullable=False),
        sa.Column("schedule_config", sa.JSON, nullable=True),
        sa.Column("max_retries", sa.Integer, nullable=False, server_default="3"),
        sa.Column("retry_delay_seconds", sa.Integer, nullable=False, server_default="60"),
        sa.Column("status", sa.String(50), nullable=False),
        sa.Column("active_run_id", sa.Uuid, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "name", name="uix_pipeline_tenant_name"),
    )

    op.create_table(
        "pipeline_runs",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("tenant_id", sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("pipeline_id", sa.Uuid, sa.ForeignKey("pipelines.id"), nullable=False),
        sa.Column("status", sa.String(50), nullable=False),
        sa.Column("worker_id", sa.String(255), nullable=True),
        sa.Column("attempt", sa.Integer, nullable=False, server_default="1"),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=True),
        sa.Column("queued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("staged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("records_extracted", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("records_written", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("records_skipped", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("error_message", sa.Text, nullable=True),
        sa.Column("checkpoint_data", sa.JSON, nullable=True),
    )
    op.create_index(
        "uix_pipeline_run_scheduled",
        "pipeline_runs",
        ["pipeline_id", "scheduled_for"],
        unique=True,
        postgresql_where=sa.text("scheduled_for IS NOT NULL"),
    )

    op.create_table(
        "run_claims",
        sa.Column("run_id", sa.Uuid, sa.ForeignKey("pipeline_runs.id"), primary_key=True),
        sa.Column("worker_id", sa.String(255), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.execute(
        "INSERT INTO tenants (id, name, created_at) "
        "SELECT gen_random_uuid(), 'default', now() "
        "WHERE NOT EXISTS (SELECT 1 FROM tenants WHERE name = 'default')"
    )


def downgrade() -> None:
    op.drop_table("run_claims")
    op.drop_index("uix_pipeline_run_scheduled", table_name="pipeline_runs")
    op.drop_table("pipeline_runs")
    op.drop_table("pipelines")
    op.drop_table("destination_configs")
    op.drop_table("source_configs")
    op.drop_table("tenants")
