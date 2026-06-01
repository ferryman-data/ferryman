import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from dataroute.db.base import Base


class Secret(Base):
    __tablename__ = "secrets"

    # id.hex is the kv: reference stored in configs — globally unique, so resolution by
    # the worker stays tenant-agnostic (the API only writes a tenant's own secret ids).
    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    ciphertext: Mapped[bytes] = mapped_column(sa.LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
    )
