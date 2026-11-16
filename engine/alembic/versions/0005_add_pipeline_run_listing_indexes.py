"""Add pipeline_run listing indexes

The paginated runs queries filter by tenant (and optionally pipeline) and order by
queued_at desc. Without these, both the page query and its COUNT(*) sequentially scan
pipeline_runs, which is the hottest table in the app.

Revision ID: 0005
Revises: 0004
Create Date: 2026-08-05
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_pipeline_runs_tenant_queued",
        "pipeline_runs",
        ["tenant_id", "queued_at"],
    )
    op.create_index(
        "ix_pipeline_runs_pipeline_queued",
        "pipeline_runs",
        ["pipeline_id", "queued_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_pipeline_runs_pipeline_queued", table_name="pipeline_runs")
    op.drop_index("ix_pipeline_runs_tenant_queued", table_name="pipeline_runs")
