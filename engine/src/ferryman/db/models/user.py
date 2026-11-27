import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ferryman.db.base import Base


class User(Base):
    # An account: one per person in the deployment, whatever organizations it belongs to. Which
    # ones, and its role in each, are its rows of memberships.
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(sa.String(320), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    # Copied into the session cookie at login and compared on every request. Bumping it
    # (logout, password change) revokes every session the user holds: cookies are signed,
    # not stored, so there is nothing server-side to delete.
    session_version: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0, server_default="0")
    # The theme the user chose in the SPA (enums.Theme), so it follows them to another browser.
    # NULL until they choose: the SPA then offers up the choice its browser holds, if any.
    theme: Mapped[str | None] = mapped_column(sa.String(10), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
    )
