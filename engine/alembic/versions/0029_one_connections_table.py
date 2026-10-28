"""One connections table: a connection is a source, a destination or both

Sources and destinations were two tables, so a database a pipeline both read from and wrote
to took two connections with the same settings and two copies of its password. They are now
one table, connections, with is_source and is_destination; every existing connection keeps
its id and has the one role it had. Pipelines' foreign keys point at the new table.

Downgrade puts each connection back in the table of each role it has: a connection that is
both becomes a source and a destination under the same id, sharing its secrets.

Revision ID: 0029
Revises: 0028
Create Date: 2026-10-28
"""
from alembic import op
import sqlalchemy as sa

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None

_OLD = {"source_configs": "source", "destination_configs": "destination"}
_COLUMNS = (
    "id, tenant_id, name, connector, config, access_roles, cloud_credential_id, created_at, "
    "updated_at"
)
_FKS = (
    ("pipelines_source_config_id_fkey", "source_config_id"),
    ("pipelines_destination_config_id_fkey", "destination_config_id"),
)


def _connection_columns() -> list:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("connector", sa.String(100), nullable=False),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("access_roles", sa.JSON(), nullable=True),
        sa.Column(
            "cloud_credential_id", sa.Uuid(), sa.ForeignKey("cloud_credentials.id"), nullable=True
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "connections",
        *_connection_columns(),
        sa.Column("is_source", sa.Boolean(), nullable=False),
        sa.Column("is_destination", sa.Boolean(), nullable=False),
        sa.CheckConstraint("is_source OR is_destination", name="ck_connections_has_role"),
    )
    for table, role in _OLD.items():
        op.execute(
            f"INSERT INTO connections ({_COLUMNS}, is_source, is_destination) "
            f"SELECT {_COLUMNS}, {role == 'source'}, {role == 'destination'} FROM {table}"
        )
    for name, column in _FKS:
        op.drop_constraint(name, "pipelines", type_="foreignkey")
        op.create_foreign_key(name, "pipelines", "connections", [column], ["id"])
    for table in _OLD:
        op.drop_table(table)


def downgrade() -> None:
    for table, role in _OLD.items():
        op.create_table(table, *_connection_columns())
        op.execute(
            f"INSERT INTO {table} ({_COLUMNS}) SELECT {_COLUMNS} FROM connections WHERE is_{role}"
        )
    for (name, column), table in zip(_FKS, _OLD):
        op.drop_constraint(name, "pipelines", type_="foreignkey")
        op.create_foreign_key(name, "pipelines", table, [column], ["id"])
    op.drop_table("connections")
