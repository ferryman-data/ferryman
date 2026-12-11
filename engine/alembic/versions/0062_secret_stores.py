"""Secret stores

An organization's secret stores outside Ferryman (an Azure Key Vault first). A connection's
secret setting can name a secret in one instead of holding a typed value; the reference is kept
in the connection's settings, so nothing here points at a connection.

Revision ID: 0062
Revises: 0061
Create Date: 2026-12-11
"""

import sqlalchemy as sa
from alembic import op

revision = "0062"
down_revision = "0061"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "secret_stores",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("type", sa.String(length=30), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("sign_in", sa.String(length=10), nullable=False),
        sa.Column("cloud_credential_id", sa.Uuid(), nullable=True),
        sa.Column("allowed_names", sa.JSON(), nullable=False),
        sa.Column("access_teams", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.ForeignKeyConstraint(["cloud_credential_id"], ["cloud_credentials.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "name", name="uq_secret_stores_tenant_name"),
    )


def downgrade() -> None:
    op.drop_table("secret_stores")
