import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ferryman.db.base import Base
from ferryman.enums import UserRole


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("tenants.id"), nullable=False)
    email: Mapped[str] = mapped_column(sa.String(320), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    # ADMIN or MEMBER (built in, ferryman/permissions.py), or the id of a row of roles. A plain
    # string: a custom role is not a member of any enum.
    role: Mapped[str] = mapped_column(
        sa.String(50),
        nullable=False,
        default=UserRole.MEMBER.value,
        server_default=UserRole.MEMBER.value,
    )
    # Copied into the session cookie at login and compared on every request. Bumping it
    # (logout, password change) revokes every session the user holds: cookies are signed,
    # not stored, so there is nothing server-side to delete.
    session_version: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0, server_default="0")
    # The theme the user chose in the SPA (enums.Theme), so it follows them to another browser.
    # NULL until they choose: the SPA then offers up the choice its browser holds, if any.
    theme: Mapped[str | None] = mapped_column(sa.String(10), nullable=True)
    # The background the user chose in the SPA (enums.Background), kept as the theme is. NULL
    # until they choose: the SPA then shows its default.
    background: Mapped[str | None] = mapped_column(sa.String(10), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
    )
