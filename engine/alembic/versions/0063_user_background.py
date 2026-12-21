"""Keep a user's background with their account

The SPA draws one of four backgrounds behind its pages, the user's choice in the account menu.
users.background holds it (CURRENT, BEAMS, STILL or BUBBLES), NULL for an account that has
chosen nothing, as users.theme does for the theme.

Revision ID: 0063
Revises: 0062
Create Date: 2026-12-21
"""

import sqlalchemy as sa
from alembic import op

revision = "0063"
down_revision = "0062"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("background", sa.String(length=10), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "background")
