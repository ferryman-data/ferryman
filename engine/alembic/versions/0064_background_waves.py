"""Rename the Current background to Waves

The first of the four backgrounds was named Current, which in a menu of backgrounds also reads
as "the one in use". It is Waves; an account that chose it keeps its choice under the new name.

Revision ID: 0064
Revises: 0063
Create Date: 2026-12-21
"""

from alembic import op

revision = "0064"
down_revision = "0063"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE users SET background = 'WAVES' WHERE background = 'CURRENT'")


def downgrade() -> None:
    op.execute("UPDATE users SET background = 'CURRENT' WHERE background = 'WAVES'")
