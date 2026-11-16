import uuid
from dataclasses import dataclass
from typing import Final, Literal

from ferryman.api.roles import permissions_of
from ferryman.db.models.user import User

USER: Final = "user"
API_KEY: Final = "api_key"


@dataclass(frozen=True)
class Principal:
    # Who is making a request: a signed-in user or an API key. Routes act on this, never on a
    # User, so a later kind of credential (an OAuth token acting for a user, with scopes) is a
    # new way to build one, not a change to every route.
    kind: Literal["user", "api_key"]
    id: uuid.UUID
    tenant_id: uuid.UUID
    name: str  # the user's email, or the key's name
    permissions: frozenset[str]
    user: User | None = None  # only for kind == "user"
    # A key's restricted connections (connection_access.can_use); a user's come from their role.
    connection_ids: frozenset[str] = frozenset()

    @property
    def label(self) -> str:
        return self.name if self.kind == USER else f"API key {self.name}"


def of_user(db, user: User) -> Principal:
    return Principal(
        kind=USER,
        id=user.id,
        tenant_id=user.tenant_id,
        name=user.email,
        permissions=permissions_of(db, user),
        user=user,
    )
