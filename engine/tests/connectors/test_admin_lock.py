import threading
import uuid

import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.orm import Session

import ferryman.db.models  # noqa: F401  (registers every model)
from ferryman.api import users as users_service
from ferryman.api.schemas import RoleChange
from ferryman.db.base import Base
from ferryman.db.models.tenant import Tenant
from ferryman.db.models.user import User
from ferryman.enums import UserRole


def _two_admins(engine) -> list[uuid.UUID]:
    with Session(engine) as s:
        tenant = Tenant(id=uuid.uuid4(), name=f"t-{uuid.uuid4().hex[:8]}")
        s.add(tenant)
        s.flush()
        ids = [uuid.uuid4(), uuid.uuid4()]
        for i in ids:
            s.add(User(id=i, tenant_id=tenant.id, email=f"{i.hex}@b.com", password_hash="x", role=UserRole.ADMIN.value))
        s.commit()
        return ids


def test_two_admins_acting_on_each_other_at_once_leave_one(pg_config):
    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    Base.metadata.create_all(engine)

    def demote(s, actor, other):
        users_service.set_role(s, actor, other, RoleChange(role=UserRole.MEMBER.value))

    for act in (demote, users_service.delete_user):
        for _ in range(5):
            pair = _two_admins(engine)
            barrier = threading.Barrier(2)
            refused: list[int] = []
            other_errors: list[BaseException] = []

            def go(me, other, act=act, barrier=barrier, refused=refused, other_errors=other_errors):
                try:
                    with Session(engine) as s:
                        # The route's own read of who is asking comes before either acts.
                        actor = s.get(User, me)
                        barrier.wait(timeout=30)
                        act(s, actor, other)
                except HTTPException as exc:
                    refused.append(exc.status_code)
                except BaseException as exc:
                    other_errors.append(exc)

            threads = [threading.Thread(target=go, args=ends) for ends in (pair, pair[::-1])]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=30)
            assert not any(t.is_alive() for t in threads)
            assert other_errors == []
            assert refused == [403]
            with Session(engine) as s:
                left = [u for u in map(lambda i: s.get(User, i), pair) if u is not None]
                assert [u.role for u in left].count(UserRole.ADMIN.value) == 1
    engine.dispose()
