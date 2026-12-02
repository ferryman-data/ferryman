"""Keep who accepted a pipeline key the source can't prove unique

A pipeline's key had to be one the source table declares, and a key ticked on a view was trusted
without a word. A key the source can't prove unique is now one somebody accepts (#580, #581):
unverified_key keeps which kind of acceptance it was, the columns it covers, who gave it and when.
A pipeline stored before this has none, so one that reads a view stops with a configuration error
until its key is accepted in its settings.

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op

revision = "0055"
down_revision = "0054"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipelines", sa.Column("unverified_key", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("pipelines", "unverified_key")
