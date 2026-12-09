"""Schema changes kept apart from their runs

What a run changed in its destination table was kept only on the run, so the retention purge took
a table's history with its old runs. Each run's changes are now a row of their own, which the
purge leaves, clearing only its link to the run. The runs still kept are copied in, each change
under its run's id.

Revision ID: 0061
Revises: 0060
Create Date: 2026-12-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0061"
down_revision = "0060"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "schema_change_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("pipeline_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("changed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.ForeignKeyConstraint(["pipeline_id"], ["pipelines.id"]),
        sa.ForeignKeyConstraint(["run_id"], ["pipeline_runs.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_schema_change_events_pipeline", "schema_change_events", ["pipeline_id", "changed_at"])
    op.create_index(
        "ix_schema_change_events_run",
        "schema_change_events",
        ["run_id"],
        postgresql_where=sa.text("run_id IS NOT NULL"),
        sqlite_where=sa.text("run_id IS NOT NULL"),
    )
    op.execute(
        "INSERT INTO schema_change_events (id, tenant_id, pipeline_id, run_id, changed_at, changes) "
        "SELECT r.id, r.tenant_id, r.pipeline_id, r.id, COALESCE(r.started_at, r.queued_at), r.schema_changes "
        "FROM pipeline_runs r "
        # A CASE, since Postgres may test the length before the type: a JSON null has none.
        "WHERE CASE WHEN json_typeof(r.schema_changes) = 'array' "
        "THEN json_array_length(r.schema_changes) > 0 ELSE false END"
    )


def downgrade() -> None:
    op.drop_index("ix_schema_change_events_run", table_name="schema_change_events")
    op.drop_index("ix_schema_change_events_pipeline", table_name="schema_change_events")
    op.drop_table("schema_change_events")
