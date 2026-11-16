"""What a pipeline does when a column's type changes, and what each run changed

A pipeline's type_change says what a run does when a source column's type changes in a way
the destination column can't take by widening: STOP (a configuration error, as before) or
REBUILD (the destination column is converted, or kept under another name and refilled). Every
existing pipeline is STOP, so none behaves differently. Each run records the changes it made
to the destination table (schema_changes), and the pipeline the destination columns the source
no longer has (columns_not_in_source).

Revision ID: 0028
Revises: 0027
Create Date: 2026-10-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "pipelines",
        sa.Column("type_change", sa.String(50), nullable=False, server_default="STOP"),
    )
    op.add_column("pipelines", sa.Column("columns_not_in_source", sa.JSON(), nullable=True))
    op.add_column("pipeline_runs", sa.Column("schema_changes", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("pipeline_runs", "schema_changes")
    op.drop_column("pipelines", "columns_not_in_source")
    op.drop_column("pipelines", "type_change")
