import threading
import uuid

import pytest
import sqlalchemy as sa
from cryptography.fernet import Fernet
from fastapi import HTTPException
from sqlalchemy.orm import Session

import ferryman.db.models  # noqa: F401  (registers every model)
from ferryman.api import connections as connections_service
from ferryman.api import pipelines as pipelines_service
from ferryman.api.places import lock_database
from ferryman.api.principal import Principal
from ferryman.api.schemas import ConnectionUpdate, PipelineCreate
from ferryman.connectors.registry import get_registry
from ferryman.db.base import Base
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.tenant import Tenant
from ferryman.enums import DeleteStrategy, PipelineStatus, ReadStrategy, ScheduleType, WriteMode
from ferryman.secrets import build_fernet

_DW = {"host": "h", "dbname": "dw", "user": "u"}


@pytest.fixture
def engine(pg_config):
    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


def _pipeline(tenant_id, name, source_id, destination_id) -> Pipeline:
    return Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        name=name,
        source_config_id=source_id,
        destination_config_id=destination_id,
        stream="orders",
        read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )


def _seed(engine, second: dict):
    # Two sources, since two creates reading through one already wait on its row, and two
    # destination connections: `first` reaches dw, `second` as given.
    with Session(engine) as s:
        t = Tenant(id=uuid.uuid4(), name="t")
        src = Connection(
            is_source=True,
            id=uuid.uuid4(),
            tenant_id=t.id,
            name="s",
            connector="postgres",
            config={**_DW, "dbname": "app"},
        )
        src2 = Connection(
            is_source=True,
            id=uuid.uuid4(),
            tenant_id=t.id,
            name="s2",
            connector="postgres",
            config={**_DW, "dbname": "app2"},
        )
        first = Connection(
            is_destination=True, id=uuid.uuid4(), tenant_id=t.id, name="first", connector="postgres", config=_DW
        )
        other = Connection(
            is_destination=True, id=uuid.uuid4(), tenant_id=t.id, name="second", connector="postgres", config=second
        )
        for row in (t, src, src2, first, other):
            s.add(row)
            s.flush()
        s.commit()
        return t.id, src.id, src2.id, first.id, other.id


def _while_another_request_holds_the_database(engine, tenant_id, src_id, first_id, request):
    # Another request has locked dw and made, through `first`, a pipeline writing public.orders,
    # not yet committed. Runs `request` beside it and says whether it waited, and how it ended.
    holder = Session(engine)
    outcome: dict = {}

    def run():
        try:
            with Session(engine) as s:
                outcome["result"] = request(s)
        except BaseException as exc:  # reported through the assertions of the caller
            outcome["error"] = exc

    thread = threading.Thread(target=run)
    try:
        lock_database(holder, get_registry().get_destination("postgres"), holder.get(Connection, first_id))
        holder.add(_pipeline(tenant_id, "a", src_id, first_id))
        holder.flush()
        thread.start()
        thread.join(1.5)
        waited = thread.is_alive()
        holder.commit()
    finally:
        # Always, so a failure here leaves no transaction holding the lock for the next test's reset.
        holder.close()
        thread.join(15)
    return waited, outcome


def test_a_create_through_another_connection_waits_and_then_finds_the_table_taken(engine):
    # #267: each create locked only its own connections, so two made at once through two
    # connections to one database both read the table as free, and both wrote it.
    tenant_id, src_id, src2_id, first_id, second_id = _seed(engine, {**_DW, "host": " H "})
    payload = PipelineCreate(
        name="b",
        source_connection_id=src2_id,
        destination_connection_id=second_id,
        stream="orders",
        read_strategy="FULL_LOAD",
        write_mode="MERGE",
        delete_strategy="IGNORE",
        primary_key_columns=["id"],
        schedule_type="MANUAL",
    )

    actor = Principal(kind="user", id=uuid.uuid4(), tenant_id=tenant_id, name="a@example.com", permissions=frozenset())

    def create(s):
        pipelines_service.lock_connections(s, actor, [src2_id, second_id])
        return pipelines_service.create_pipeline(s, tenant_id, payload, "a@example.com")

    waited, outcome = _while_another_request_holds_the_database(engine, tenant_id, src_id, first_id, create)

    assert waited, f"the create didn't wait for the other one: {outcome}"
    error = outcome.get("error")
    assert isinstance(error, HTTPException), outcome
    assert (error.status_code, error.detail) == (
        409,
        "public.orders is already written by: a (through first). Choose another table or schema.",
    )
    with Session(engine) as s:
        assert s.scalars(sa.select(Pipeline.name)).all() == ["a"]


def test_a_connection_moved_onto_the_database_waits_and_then_finds_the_table_taken(engine):
    # The edit's place check is the same test: a connection moved to dw while a pipeline was being
    # made there, each writing public.orders, read it as free too.
    tenant_id, src_id, src2_id, first_id, second_id = _seed(engine, {**_DW, "host": "elsewhere"})
    with Session(engine) as s:
        s.add(_pipeline(tenant_id, "b", src2_id, second_id))
        s.commit()
    actor = Principal(
        kind="user",
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        name="admin",
        permissions=frozenset({"connections:use", "connections:update", "pipelines:update"}),
    )
    payload = ConnectionUpdate(name="second", config={**_DW, "password": "s3cret"})
    fernet = build_fernet(Fernet.generate_key().decode())

    def move(s):
        return connections_service.update_connection(s, fernet, actor, second_id, payload)

    waited, outcome = _while_another_request_holds_the_database(engine, tenant_id, src_id, first_id, move)

    assert waited, f"the move didn't wait for the create: {outcome}"
    error = outcome.get("error")
    assert isinstance(error, HTTPException), outcome
    assert (error.status_code, error.detail) == (
        409,
        "After this change b would write public.orders, which is already written by: a (through first).",
    )
    with Session(engine) as s:
        assert s.get(Connection, second_id).config["host"] == "elsewhere"
