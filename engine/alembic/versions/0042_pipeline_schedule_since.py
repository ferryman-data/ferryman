"""Record when a pipeline's set-time schedule was last set

A TIME_OF_DAY pipeline (#430) runs at the first set time after its latest run. Edited to add a
time earlier today, or switched from another schedule long after its last run, that first time
is already past and the pipeline would run at once. pipelines.schedule_since is when the schedule
was last set, and only times after it are run.

Revision ID: 0042
Revises: 0041
Create Date: 2026-11-26
"""

import sqlalchemy as sa
from alembic import op

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipelines", sa.Column("schedule_since", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("pipelines", "schedule_since")
