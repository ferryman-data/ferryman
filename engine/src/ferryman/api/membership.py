import uuid
from dataclasses import dataclass

from sqlalchemy import select

from ferryman.db.models.membership import Membership
from ferryman.db.models.tenant import Tenant
from ferryman.db.models.user import User


@dataclass(frozen=True)
class Member:
    # A signed-in person in one organization: the account, and the role it has there. Services
    # act on this, never on a User alone, which belongs to no organization by itself.
    user: User
    tenant_id: uuid.UUID
    role: str

    @property
    def id(self) -> uuid.UUID:
        return self.user.id

    @property
    def email(self) -> str:
        return self.user.email


def member_of(db, user: User, tenant_id) -> Member | None:
    row = db.get(Membership, (user.id, tenant_id))
    return Member(user=user, tenant_id=row.tenant_id, role=str(row.role)) if row is not None else None


def organizations_of(db, user_id) -> list[dict]:
    rows = db.execute(
        select(Tenant.id, Tenant.name)
        .join(Membership, Membership.tenant_id == Tenant.id)
        .where(Membership.user_id == user_id)
        .order_by(Tenant.name, Tenant.id)
    )
    return [{"id": tenant_id, "name": name} for tenant_id, name in rows]


def members(db, tenant_id) -> list[Member]:
    rows = db.execute(
        select(User, Membership.role)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.tenant_id == tenant_id)
        .order_by(User.email)
    )
    return [Member(user=user, tenant_id=tenant_id, role=str(role)) for user, role in rows]
