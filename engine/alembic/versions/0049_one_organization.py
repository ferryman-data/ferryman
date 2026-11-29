"""Go back to one organization per deployment

A deployment held several organizations and an account a role in each (memberships, 0043). It
holds one again: users.tenant_id and users.role come back, filled from each account's
membership, and memberships goes. An account that was in several organizations stays in the one
it joined first, out of the others' teams. Nothing merges organizations, and nothing checks one
organization's destination tables against another's, so only the oldest organization that still
has a user keeps running: every other one keeps everything it has, with its active pipelines,
jobs and connections paused. A custom role loses the organization:create permission, which is gone.

Revision ID: 0049
Revises: 0048
Create Date: 2026-11-29
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0049"
down_revision = "0048"
branch_labels = None
depends_on = None

_NOT_KEPT = (
    "tenant_id IS DISTINCT FROM (SELECT t.id FROM tenants t WHERE t.id IN (SELECT tenant_id FROM users) "
    "ORDER BY t.created_at, t.id LIMIT 1)"
)


def upgrade() -> None:
    op.add_column("users", sa.Column("role", sa.String(length=50), nullable=False, server_default="MEMBER"))
    op.add_column("users", sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=True))
    op.execute(
        "UPDATE users SET tenant_id = m.tenant_id, role = m.role FROM memberships m "
        "WHERE m.user_id = users.id AND (m.created_at, m.tenant_id) = "
        "(SELECT created_at, tenant_id FROM memberships WHERE user_id = users.id "
        "ORDER BY created_at, tenant_id LIMIT 1)"
    )
    op.execute("DELETE FROM team_members WHERE user_id IN (SELECT id FROM users WHERE tenant_id IS NULL)")
    op.execute("DELETE FROM users WHERE tenant_id IS NULL")
    op.execute(
        "DELETE FROM team_members tm USING teams t, users u "
        "WHERE t.id = tm.team_id AND u.id = tm.user_id AND t.tenant_id <> u.tenant_id"
    )
    op.alter_column("users", "tenant_id", nullable=False)
    op.drop_index("ix_memberships_tenant_id", table_name="memberships")
    op.drop_table("memberships")
    op.drop_index("uq_tenants_name", table_name="tenants")
    op.execute(f"UPDATE pipelines SET status = 'PAUSED' WHERE status = 'ACTIVE' AND {_NOT_KEPT}")
    op.execute(f"UPDATE jobs SET status = 'PAUSED' WHERE status = 'ACTIVE' AND {_NOT_KEPT}")
    # A run already queued, a job run under way among them, is held by its connection alone.
    op.execute(f"UPDATE connections SET status = 'PAUSED' WHERE status = 'ACTIVE' AND {_NOT_KEPT}")
    bind = op.get_bind()
    for role_id, permissions in bind.execute(sa.text("SELECT id, permissions FROM roles")).fetchall():
        held = permissions if isinstance(permissions, list) else json.loads(permissions)
        if "organization:create" in held:
            bind.execute(
                sa.text("UPDATE roles SET permissions = CAST(:permissions AS json) WHERE id = :id"),
                {"permissions": json.dumps([p for p in held if p != "organization:create"]), "id": role_id},
            )


def downgrade() -> None:
    op.create_index("uq_tenants_name", "tenants", [sa.text("lower(name)")], unique=True)
    op.create_table(
        "memberships",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), primary_key=True),
        sa.Column("role", sa.String(length=50), nullable=False, server_default="MEMBER"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_memberships_tenant_id", "memberships", ["tenant_id"])
    op.execute("INSERT INTO memberships (user_id, tenant_id, role) SELECT id, tenant_id, role FROM users")
    op.drop_column("users", "tenant_id")
    op.drop_column("users", "role")
