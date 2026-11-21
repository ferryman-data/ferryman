"""Let a pipeline choose the lineage columns its table carries

A target table recorded only when a row was last read (`_extracted_at`) and, under soft delete, when
it was marked deleted. pipelines.lineage_columns is the lineage columns a pipeline writes besides:
`run_id` (`_run_id`, the run that last wrote the row) and `first_seen_at` (`_first_seen_at`, when the
row first arrived), each opt-in (#451). NULL is none, as every pipeline has until it asks.
pipelines.columns_not_written is Ferryman's own columns the table has that the pipeline no longer
writes (a lineage column turned off, `_deleted_at` once it stops soft-deleting), as its latest run
found them: they are kept, never dropped.

Revision ID: 0038
Revises: 0037
Create Date: 2026-11-20
"""

import sqlalchemy as sa
from alembic import op

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipelines", sa.Column("lineage_columns", sa.JSON(none_as_null=True), nullable=True))
    op.add_column("pipelines", sa.Column("columns_not_written", sa.JSON(none_as_null=True), nullable=True))


def downgrade() -> None:
    op.drop_column("pipelines", "columns_not_written")
    op.drop_column("pipelines", "lineage_columns")
