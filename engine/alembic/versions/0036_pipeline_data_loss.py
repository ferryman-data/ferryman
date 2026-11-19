"""Record the columns a pipeline's destination holds less of, and who accepted each

A destination can hold less than its source sends: SQL Server's seventh fractional digit of a time
in Postgres or Delta, a numeric with no declared scale rounded to 18 places in SQL Server or Delta.
Nothing said so (#264). pipelines.data_loss_acknowledged keeps every such column someone accepted,
with who and when; pipelines.data_loss_unacknowledged is what the latest run found that nobody did.

Revision ID: 0036
Revises: 0035
Create Date: 2026-11-19
"""

import sqlalchemy as sa
from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipelines", sa.Column("data_loss_acknowledged", sa.JSON(), nullable=True))
    op.add_column("pipelines", sa.Column("data_loss_unacknowledged", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("pipelines", "data_loss_unacknowledged")
    op.drop_column("pipelines", "data_loss_acknowledged")
