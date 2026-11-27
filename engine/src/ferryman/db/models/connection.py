import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ferryman.db.base import Base
from ferryman.enums import ConnectionStatus


class Connection(Base):
    __tablename__ = "connections"
    __table_args__ = (
        sa.CheckConstraint("is_source OR is_destination", name="ck_connections_has_role"),
        # The wizard's pickers and the pipeline page tell connections apart by name alone.
        sa.UniqueConstraint("tenant_id", "name", name="uix_connection_tenant_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False)
    name: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    connector: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    # What pipelines may do with it: read from it, write to it, or both, with one config and
    # one set of secrets.
    is_source: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=False)
    is_destination: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=False)
    config: Mapped[dict] = mapped_column(sa.JSON, nullable=False)
    # The teams whose members, besides an Admin, may use this connection's credentials (test,
    # tables, pipelines created, changed or run); NULL is everyone with the permission, [] is
    # admins only.
    # none_as_null: a plain sa.JSON stores None as JSON null, which IS NOT NULL.
    access_teams: Mapped[list | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    # The organization's cloud credential this connection signs in with, in place of a password:
    # the token the cloud gives for it is sent as the password (secrets.resolve_connection).
    cloud_credential_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("cloud_credentials.id"), nullable=True
    )
    # ACTIVE, or held: PAUSED or DISABLED, when nothing runs through it (connection_state). Changed
    # only by its four actions, never by an edit.
    status: Mapped[ConnectionStatus] = mapped_column(
        sa.Enum(ConnectionStatus, name="connection_status", native_enum=False, length=50),
        nullable=False,
        default=ConnectionStatus.ACTIVE,
        server_default=ConnectionStatus.ACTIVE.value,
    )
    # The most runs that read or write through it at one time (run_limits); NULL is no limit.
    max_concurrent_runs: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    @property
    def roles(self) -> list[str]:
        return [r for r, on in (("source", self.is_source), ("destination", self.is_destination)) if on]
