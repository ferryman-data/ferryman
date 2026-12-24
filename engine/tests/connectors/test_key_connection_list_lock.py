import threading
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import sqlalchemy as sa
from sqlalchemy.orm import Session

import ferryman.db.models  # noqa: F401  (registers every model)
from ferryman.api import connections as connections_service
from ferryman.api.principal import API_KEY, Principal
from ferryman.db.base import Base
from ferryman.db.models.api_key import ApiKey
from ferryman.db.models.tenant import Tenant

WRITERS = 6


def _engine(pg_config):
    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    Base.metadata.create_all(engine)
    return engine


def _key(engine) -> Principal:
    with Session(engine) as s:
        tenant = Tenant(id=uuid.uuid4(), name=f"t-{uuid.uuid4().hex[:8]}")
        s.add(tenant)
        s.flush()
        key = ApiKey(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name="files",
            prefix=uuid.uuid4().hex[:12],
            secret_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            permissions=["connections:create"],
            created_by_email="a@b.com",
            expires_at=datetime.now(timezone.utc) + timedelta(days=1),
        )
        s.add(key)
        s.commit()
        return Principal(
            kind=API_KEY,
            id=key.id,
            tenant_id=tenant.id,
            name="files",
            permissions=frozenset({"connections:create", "connections:delete"}),
        )


def _restricted(name: str) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        roles=["source"],
        connector="postgres",
        config={"host": "h", "dbname": name, "user": "u"},
        access_teams=[],
        cloud_credential_id=None,
        max_concurrent_runs=None,
    )


def _together(acts) -> list[BaseException]:
    barrier = threading.Barrier(len(acts))
    errors: list[BaseException] = []

    def go(act):
        try:
            barrier.wait(timeout=30)
            act()
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=go, args=(act,)) for act in acts]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads)
    return errors


def test_connections_a_key_makes_at_once_are_all_on_its_list(pg_config):
    # Each save adds to the key's list what it made. Read without the key's lock, two at once
    # each wrote back the list without the other's: the key was locked out of one it had just made.
    engine = _engine(pg_config)
    actor = _key(engine)
    made: list[str] = []

    def create(n):
        with Session(engine) as s:
            made.append(connections_service.create_connection(s, None, actor, _restricted(f"c{n}"))["id"])

    assert _together([lambda n=n: create(n) for n in range(WRITERS)]) == []
    with Session(engine) as s:
        assert sorted(s.get(ApiKey, actor.id).connection_ids) == sorted(made)
    engine.dispose()


def test_a_delete_and_a_save_at_once_leave_the_key_s_list_right(pg_config):
    # A delete takes its connection off every key's list while saves add to it: neither puts
    # back what the other took out or added, and neither waits on the other for ever.
    engine = _engine(pg_config)
    for _ in range(5):
        actor = _key(engine)
        with Session(engine) as s:
            old = connections_service.create_connection(s, None, actor, _restricted("old"))["id"]
        made: list[str] = []

        def create(n, made=made, actor=actor):
            with Session(engine) as s:
                made.append(connections_service.create_connection(s, None, actor, _restricted(f"n{n}"))["id"])

        # The key as its next request reads it: "old" is on its list.
        holder = replace(actor, connection_ids=frozenset({old}))

        def delete(holder=holder, old=old):
            with Session(engine) as s:
                connections_service.delete_connection(s, holder, uuid.UUID(old))

        assert _together([delete, *[lambda n=n: create(n) for n in range(WRITERS - 1)]]) == []
        with Session(engine) as s:
            assert sorted(s.get(ApiKey, actor.id).connection_ids) == sorted(made)
    engine.dispose()
