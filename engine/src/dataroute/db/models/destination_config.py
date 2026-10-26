import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from dataroute.db.base import Base


class DestinationConfig(Base):
    __tablename__ = "destination_configs"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    connector: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    config: Mapped[dict] = mapped_column(sa.JSON, nullable=False)
    # The roles, besides the built-in Admin, that may use this connection's credentials (test,
    # tables, new pipelines); NULL is everyone holding connections:use, [] is admins only.
    # none_as_null: a plain sa.JSON stores None as JSON null, which IS NOT NULL.
    access_roles: Mapped[list | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    # The organisation's cloud credential this connection signs in with, in place of a password:
    # the token the cloud gives for it is sent as the password (secrets.resolve_connection).
    cloud_credential_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("cloud_credentials.id"), nullable=True
    )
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
