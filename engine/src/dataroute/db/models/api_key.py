import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from dataroute.db.base import Base


class ApiKey(Base):
    # A machine credential owned by the tenant, not by a person: it holds its own permissions
    # and outlives whoever created it. Revoking deletes the row; the audit log keeps the history.
    __tablename__ = "api_keys"
    __table_args__ = (sa.UniqueConstraint("tenant_id", "name", name="uq_api_keys_tenant_name"),)

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    # The key's first characters, to recognise it in a list; never enough to use it.
    prefix: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    # sha256 of the whole key: it is 256 random bits, so a slow hash would add only request time.
    secret_hash: Mapped[str] = mapped_column(sa.String(64), nullable=False, unique=True)
    permissions: Mapped[list] = mapped_column(sa.JSON, nullable=False)
    # The restricted connections (access_roles set) this key may use; it has no role to match.
    connection_ids: Mapped[list | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    # The client addresses and ranges the key may be used from; empty or NULL means any.
    allowed_ips: Mapped[list | None] = mapped_column(sa.JSON(none_as_null=True), nullable=True)
    # Copied in with no foreign key, like the audit log's actor: deleting the user who made a
    # key must not touch the key.
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    created_by_email: Mapped[str] = mapped_column(sa.String(320), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
    )
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    # When the alert channels were told this key is about to expire; set once, by the update
    # that wins, so scheduler replicas don't both send it.
    expiry_alerted_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
