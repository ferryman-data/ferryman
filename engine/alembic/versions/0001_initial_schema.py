"""Initial schema

Revision ID: 0001
Revises:
Create Date: 2026-05-28
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tenants",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "source_configs",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("connector", sa.String(100), nullable=False),
        sa.Column("config", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "destination_configs",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("connector", sa.String(100), nullable=False),
        sa.Column("config", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "pipelines",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("description", sa.Text, nullable=True),
        sa.Column("source_config_id", UUID(as_uuid=True), sa.ForeignKey("source_configs.id"), nullable=False),
        sa.Column("destination_config_id", UUID(as_uuid=True), sa.ForeignKey("destination_configs.id"), nullable=False),
        sa.Column("stream", sa.String(255), nullable=False),
        sa.Column("read_strategy", sa.String(50), nullable=False),
        sa.Column("primary_key_columns", JSONB, nullable=False),
        sa.Column("write_mode", sa.String(50), nullable=False),
        sa.Column("delete_strategy", sa.String(50), nullable=False),
        sa.Column("schedule_type", sa.String(50), nullable=False),
        sa.Column("schedule_config", JSONB, nullable=True),
        sa.Column("max_retries", sa.Integer, nullable=False, server_default="3"),
        sa.Column("retry_delay_seconds", sa.Integer, nullable=False, server_default="60"),
        sa.Column("status", sa.String(50), nullable=False),
        sa.Column("active_run_id", UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "name", name="uix_pipeline_tenant_name"),
    )

    op.create_table(
        "pipeline_runs",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("pipeline_id", UUID(as_uuid=True), sa.ForeignKey("pipelines.id"), nullable=False),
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
        sa.Column("checkpoint_data", JSONB, nullable=True),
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
        sa.Column("run_id", UUID(as_uuid=True), sa.ForeignKey("pipeline_runs.id"), primary_key=True),
        sa.Column("worker_id", sa.String(255), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_foreign_key(
        "fk_pipeline_active_run",
        "pipelines",
        "pipeline_runs",
        ["active_run_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.execute(
        "INSERT INTO tenants (id, name, created_at) "
        "VALUES (gen_random_uuid(), 'default', now())"
    )


def downgrade() -> None:
    op.drop_constraint("fk_pipeline_active_run", "pipelines", type_="foreignkey")
    op.drop_table("run_claims")
    op.drop_index("uix_pipeline_run_scheduled", table_name="pipeline_runs")
    op.drop_table("pipeline_runs")
    op.drop_table("pipelines")
    op.drop_table("destination_configs")
    op.drop_table("source_configs")
    op.drop_table("tenants")
