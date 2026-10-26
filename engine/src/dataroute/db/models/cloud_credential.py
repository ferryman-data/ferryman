import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from dataroute.db.base import Base


class CloudCredential(Base):
    # An organisation's sign-in to a cloud (an Entra service principal, an AWS access key) that
    # connections can use instead of a database password, managed in one place.
    __tablename__ = "cloud_credentials"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "name", name="uq_cloud_credentials_tenant_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    # "azure" or "aws"; fixed once created.
    provider: Mapped[str] = mapped_column(sa.String(10), nullable=False)
    # The non-secret half, shown back: Azure's directory and client ids; AWS's access key id,
    # region and the role to assume.
    settings: Mapped[dict] = mapped_column(sa.JSON, nullable=False)
    # The client secret or secret access key, encrypted in `secrets` like a connection's
    # password and never returned.
    secret_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("secrets.id"), nullable=False
    )
    # The roles, besides the built-in Admin, that may give a connection this credential; [] is
    # admins only (a new credential's default), NULL every role that may create connections.
    access_roles: Mapped[list | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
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
