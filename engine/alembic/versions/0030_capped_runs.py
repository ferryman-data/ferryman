"""An incremental pipeline can cap the rows one run reads

A pipeline's max_rows_per_run caps how many rows an INCREMENTAL run reads; a run that reaches
it leaves where it stopped in its checkpoint, and the next run carries on from there. backfill
counts the rows of such a pass while it is under way. Both are NULL for every existing pipeline,
so none behaves differently.

Revision ID: 0030
Revises: 0029
Create Date: 2026-10-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipelines", sa.Column("max_rows_per_run", sa.Integer(), nullable=True))
    op.add_column("pipelines", sa.Column("backfill", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("pipelines", "backfill")
    op.drop_column("pipelines", "max_rows_per_run")
