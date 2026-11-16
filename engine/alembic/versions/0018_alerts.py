"""Alert channels, the alert outbox, and each pipeline's open alerts

Nobody was told when a pipeline failed: a FAILED or CONFIG_ERROR run was visible only to
someone who opened the UI. A tenant's alert channels (webhooks, the URL kept in `secrets`)
receive an alert when a run fails for good, when the pipeline recovers, and when an SLA is
missed or met again. Deliveries are an outbox the scheduler sends from.

Revision ID: 0018
Revises: 0017
Create Date: 2026-10-24
"""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "alert_channels",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("url_secret_id", sa.Uuid(), sa.ForeignKey("secrets.id"), nullable=False),
        sa.Column("url_host", sa.String(255), nullable=False),
        sa.Column("format", sa.String(20), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "name", name="uq_alert_channels_tenant_name"),
    )
    op.create_table(
        "alert_deliveries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("channel_id", sa.Uuid(), nullable=True),
        sa.Column("channel_name", sa.String(100), nullable=False),
        sa.Column("pipeline_id", sa.Uuid(), nullable=True),
        sa.Column("pipeline_name", sa.String(255), nullable=True),
        sa.Column("event", sa.String(30), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_alert_deliveries_tenant_created", "alert_deliveries", ["tenant_id", "created_at"])
    op.create_index(
        "ix_alert_deliveries_pending",
        "alert_deliveries",
        ["next_attempt_at"],
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.add_column("pipelines", sa.Column("alert_failure_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("pipelines", sa.Column("alert_sla_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("pipelines", "alert_sla_at")
    op.drop_column("pipelines", "alert_failure_at")
    op.drop_index("ix_alert_deliveries_pending", table_name="alert_deliveries")
    op.drop_index("ix_alert_deliveries_tenant_created", table_name="alert_deliveries")
    op.drop_table("alert_deliveries")
    op.drop_table("alert_channels")
