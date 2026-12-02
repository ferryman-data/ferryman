import uuid
from dataclasses import dataclass
from typing import Final, Literal, cast

from sqlalchemy import select

from ferryman.api.roles import permissions_of
from ferryman.db.models.team import Team, TeamMember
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
    # Only for kind == "user": the person.
    user: User | None = None
    # A key's restricted connections (connection_access.can_use); a user's come from their teams.
    connection_ids: frozenset[str] = frozenset()
    # Only for kind == "user": the teams they are in.
    team_ids: frozenset[str] = frozenset()

    @property
    def label(self) -> str:
        return self.name if self.kind == USER else f"API key {self.name}"


def user_of(actor: Principal) -> User:
    # For routes whose permissions no key can be given (permissions.KEY_GRANTABLE): the caller is a person.
    return cast(User, actor.user)


def of_user(db, user: User) -> Principal:
    return Principal(
        kind=USER,
        id=user.id,
        tenant_id=user.tenant_id,
        name=user.email,
        permissions=permissions_of(db, user),
        user=user,
        team_ids=team_ids_of(db, user.id, user.tenant_id),
    )


def team_ids_of(db, user_id, tenant_id) -> frozenset[str]:
    rows = db.scalars(
        select(TeamMember.team_id)
        .join(Team, Team.id == TeamMember.team_id)
        .where(TeamMember.user_id == user_id, Team.tenant_id == tenant_id)
    )
    return frozenset(str(team_id) for team_id in rows)
