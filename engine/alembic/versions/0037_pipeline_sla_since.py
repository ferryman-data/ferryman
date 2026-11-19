"""Record when a pipeline last began to be measured against its SLA

A pipeline's SLA was measured from its last successful run, so one resumed after a long pause (or
enabled, or switched to SLA_DRIVEN) was late the moment it came back: "missed its SLA", then "within
its SLA again" once its first run finished (#252). pipelines.sla_since is when it last began to be
both ACTIVE and SLA_DRIVEN, and the SLA is measured from the later of that and its last successful
read. Pipelines resumed before this upgrade have none, and are measured as before.

Revision ID: 0037
Revises: 0036
Create Date: 2026-11-19
"""

import sqlalchemy as sa
from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipelines", sa.Column("sla_since", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("pipelines", "sla_since")
