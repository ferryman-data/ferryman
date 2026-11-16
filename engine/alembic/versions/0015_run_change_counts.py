"""Add per-run insert, update and delete counts

records_written lumped inserts and updates together and the merge dropped the delete count, so
pipeline detail could not chart them. NULL on every run made before this: the counts were never
recorded, and 0 would claim they were.

Revision ID: 0015
Revises: 0014
Create Date: 2026-10-23
"""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

_COLUMNS = ("records_inserted", "records_updated", "records_deleted")


def upgrade() -> None:
    for name in _COLUMNS:
        op.add_column("pipeline_runs", sa.Column(name, sa.BigInteger(), nullable=True))


def downgrade() -> None:
    for name in reversed(_COLUMNS):
        op.drop_column("pipeline_runs", name)
