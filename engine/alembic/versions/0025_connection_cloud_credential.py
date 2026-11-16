"""A connection may sign in with a cloud credential

A connection signed in with its own user and password. It may now sign in with one of the
organisation's cloud credentials instead: the worker gets a token from the cloud for each run
and sends it as the password. The foreign key keeps a credential from being deleted while a
connection still uses it.

Revision ID: 0025
Revises: 0024
Create Date: 2026-10-26
"""

import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None

_TABLES = ("source_configs", "destination_configs")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(table, sa.Column("cloud_credential_id", sa.Uuid(), nullable=True))
        op.create_foreign_key(
            f"{table}_cloud_credential_id_fkey",
            table,
            "cloud_credentials",
            ["cloud_credential_id"],
            ["id"],
        )


def downgrade() -> None:
    for table in _TABLES:
        op.drop_constraint(f"{table}_cloud_credential_id_fkey", table, type_="foreignkey")
        op.drop_column(table, "cloud_credential_id")
