import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ferryman.db.base import Base


class SecretStore(Base):
    # An organization's secret store outside Ferryman (an Azure Key Vault), which a connection's
    # secret setting can name a secret in, instead of holding a value typed into Ferryman
    # (#636). Ferryman only reads it.
    __tablename__ = "secret_stores"
    __table_args__ = (sa.UniqueConstraint("tenant_id", "name", name="uq_secret_stores_tenant_name"),)

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False)
    name: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    # secret_stores.AZURE_KEY_VAULT; fixed once created.
    type: Mapped[str] = mapped_column(sa.String(30), nullable=False)
    # Which store: the vault's name, and with the host's identity optionally which of its
    # user-assigned identities (client_id).
    settings: Mapped[dict] = mapped_column(sa.JSON, nullable=False)
    # How Ferryman signs in to it: "host", the identity of the host each process runs on, or
    # "credential", the cloud credential below.
    sign_in: Mapped[str] = mapped_column(sa.String(10), nullable=False)
    cloud_credential_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("cloud_credentials.id"), nullable=True
    )
    # The secrets it gives out: names, or a prefix ending in `*`. A reference to any other name
    # is refused when saved and again when read; [] gives out none.
    allowed_names: Mapped[list] = mapped_column(sa.JSON, nullable=False)
    # The teams whose members, besides an Admin, may name its secrets on a connection; [] is
    # admins only (a new store's default), NULL everyone who may edit connections.
    access_teams: Mapped[list | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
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
