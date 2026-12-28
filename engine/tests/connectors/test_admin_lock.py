import threading
import time
import uuid

import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.orm import Session

import ferryman.db.models  # noqa: F401  (registers every model)
from ferryman.api import roles as roles_service
from ferryman.api import users as users_service
from ferryman.api.schemas import RoleChange
from ferryman.db.base import Base
from ferryman.db.models.role import Role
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


def test_a_role_deleted_as_it_is_given_is_never_both(pg_config):
    # The delete counted its users while the role was being given: that user kept a role nobody
    # has, which holds nothing.
    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    Base.metadata.create_all(engine)
    for delete_first in (True, False) * 5:
        admin, other = _two_admins(engine)
        with Session(engine) as s:
            tenant_id = s.get(User, admin).tenant_id
            s.get(User, other).role = UserRole.MEMBER.value
            role = Role(id=uuid.uuid4(), tenant_id=tenant_id, name="r", permissions=["runs:view"])
            s.add(role)
            s.commit()
            key = str(role.id)
        barrier = threading.Barrier(2)
        refused: list[int] = []
        other_errors: list[BaseException] = []

        def go(act, late, barrier=barrier, refused=refused, other_errors=other_errors, admin=admin):
            try:
                with Session(engine) as s:
                    actor = s.get(User, admin)
                    barrier.wait(timeout=30)
                    if late:
                        time.sleep(0.005)
                    act(s, actor)
            except HTTPException as exc:
                refused.append(exc.status_code)
            except BaseException as exc:
                other_errors.append(exc)

        give = lambda s, a, other=other, key=key: users_service.set_role(s, a, other, RoleChange(role=key))  # noqa: E731
        delete = lambda s, a, key=key: roles_service.delete_role(s, a, key)  # noqa: E731
        threads = [
            threading.Thread(target=go, args=(give, delete_first)),
            threading.Thread(target=go, args=(delete, not delete_first)),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        assert not any(t.is_alive() for t in threads)
        assert other_errors == []
        assert refused in ([400], [409])
        with Session(engine) as s:
            held = s.get(User, other).role
            assert (held == key) == (s.get(Role, uuid.UUID(key)) is not None)
    engine.dispose()
