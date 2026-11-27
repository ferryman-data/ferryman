"""Add teams, and restrict connections and cloud credentials to them

A connection or a cloud credential was restricted to roles (access_roles), which made a role both
what someone may do and which things they may do it to, and a user holds one role (#525). teams
and team_members group an organization's users, and access_teams lists the teams, besides Admin,
that may use a connection or credential. Each role an access list named becomes a team of the same
name holding the users who had that role, so nobody loses or gains access by the upgrade. Two
roles whose names differ only by a capital (the roles' constraint allowed them) stay two teams,
the second with a number after its name: one team for both would give each the other's access.

Revision ID: 0044
Revises: 0043
Create Date: 2026-11-26
"""

import json
import uuid

import sqlalchemy as sa
from alembic import op

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None

_RESTRICTED = ("connections", "cloud_credentials")


def _free_name(taken: set, tenant_id, name: str) -> str:
    free, n = name, 1
    while (tenant_id, free.lower()) in taken:
        n += 1
        free = f"{name[: 60 - len(f' ({n})')]} ({n})"
    taken.add((tenant_id, free.lower()))
    return free


def _team_for(bind, teams: dict, taken: set, tenant_id, role: str) -> str | None:
    if (tenant_id, role) in teams:
        return teams[tenant_id, role]
    if role == "MEMBER":
        name = "Member"
    else:
        try:
            name = bind.execute(
                sa.text("SELECT name FROM roles WHERE id = :id AND tenant_id = :tenant"),
                {"id": uuid.UUID(role), "tenant": tenant_id},
            ).scalar()
        except ValueError:
            name = None
    if name is None:
        # A role deleted since: it gave nobody access, and no team stands for it.
        teams[tenant_id, role] = None
        return None
    team_id = uuid.uuid4()
    bind.execute(
        sa.text("INSERT INTO teams (id, tenant_id, name) VALUES (:id, :tenant, :name)"),
        {"id": team_id, "tenant": tenant_id, "name": _free_name(taken, tenant_id, name)},
    )
    bind.execute(
        sa.text(
            "INSERT INTO team_members (team_id, user_id) "
            "SELECT :team, user_id FROM memberships WHERE tenant_id = :tenant AND role = :role"
        ),
        {"team": team_id, "tenant": tenant_id, "role": role},
    )
    teams[tenant_id, role] = str(team_id)
    return teams[tenant_id, role]


def upgrade() -> None:
    op.create_table(
        "teams",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("description", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("uq_teams_tenant_name", "teams", ["tenant_id", sa.text("lower(name)")], unique=True)
    op.create_table(
        "team_members",
        sa.Column("team_id", sa.Uuid(), sa.ForeignKey("teams.id"), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_team_members_user_id", "team_members", ["user_id"])
    bind = op.get_bind()
    teams: dict = {}
    taken: set = set()
    for table in _RESTRICTED:
        op.alter_column(table, "access_roles", new_column_name="access_teams")
        rows = bind.execute(sa.text(f"SELECT id, tenant_id, access_teams FROM {table} WHERE access_teams IS NOT NULL"))
        for row_id, tenant_id, access in rows.fetchall():
            if not isinstance(access, list):
                continue
            found = [_team_for(bind, teams, taken, tenant_id, str(role)) for role in access]
            bind.execute(
                sa.text(f"UPDATE {table} SET access_teams = CAST(:access AS JSON) WHERE id = :id"),
                {"access": json.dumps(sorted(team for team in found if team is not None)), "id": row_id},
            )


def downgrade() -> None:
    # The teams' members are not put back into roles: every restricted connection and credential
    # becomes one for admins only, which loses access and never gives any.
    bind = op.get_bind()
    for table in _RESTRICTED:
        bind.execute(sa.text(f"UPDATE {table} SET access_teams = CAST('[]' AS JSON) WHERE access_teams IS NOT NULL"))
        op.alter_column(table, "access_teams", new_column_name="access_roles")
    op.drop_index("ix_team_members_user_id", table_name="team_members")
    op.drop_table("team_members")
    op.drop_table("teams")
