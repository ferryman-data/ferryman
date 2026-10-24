"""Index run and audit history by age, for the retention purge

The scheduler deletes runs queued and audit events created before a cutoff, across every
tenant; the existing indexes lead with the tenant or the pipeline and can't serve that range.

Revision ID: 0017
Revises: 0016
Create Date: 2026-10-24
"""
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_pipeline_runs_queued_at", "pipeline_runs", ["queued_at"])
    op.create_index("ix_audit_events_created_at", "audit_events", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_audit_events_created_at", table_name="audit_events")
    op.drop_index("ix_pipeline_runs_queued_at", table_name="pipeline_runs")
