"""Record every pipeline this deployment makes, so slot cleanup drops only its own slots

Slot cleanup dropped every inactive dr_slot_* slot on a source database whose pipeline wasn't one
of this deployment's CDC pipelines, including another deployment's slots between its runs. Cleanup
now drops only slots named for a pipeline in pipeline_slots, which pipeline create writes and
pipeline delete keeps. This records every pipeline there is now, of any read strategy, since one
that left CDC may still hold its slot. Slots of pipelines deleted before this upgrade aren't
recorded, so cleanup no longer drops them: drop those by hand.

Revision ID: 0033
Revises: 0032
Create Date: 2026-10-31
"""

import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pipeline_slots",
        sa.Column("pipeline_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("pipeline_id"),
    )
    op.execute("INSERT INTO pipeline_slots (pipeline_id) SELECT id FROM pipelines")


def downgrade() -> None:
    op.drop_table("pipeline_slots")
