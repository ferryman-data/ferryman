import threading
import uuid

import sqlalchemy as sa
from sqlalchemy.orm import Session

import ferryman.db.models  # noqa: F401  (registers every model)
from ferryman.api import connections as connections_service
from ferryman.api.principal import Principal
from ferryman.db.base import Base
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.tenant import Tenant
from ferryman.enums import (
    ConnectionStatus,
    DeleteStrategy,
    PipelineStatus,
    ReadStrategy,
    ScheduleType,
    WriteMode,
)


def _seed(engine):
    # One pipeline whose source and destination are both paused.
    with Session(engine) as s:
        t = Tenant(id=uuid.uuid4(), name=f"t-{uuid.uuid4().hex[:8]}")
        s.add(t)
        s.flush()
        ends = []
        for role in ("source", "destination"):
            c = Connection(
                id=uuid.uuid4(),
                tenant_id=t.id,
                name=f"{role}-{uuid.uuid4().hex[:8]}",
                connector="postgres",
                config={"host": "h", "dbname": role, "user": "u"},
                is_source=role == "source",
                is_destination=role == "destination",
                status=ConnectionStatus.PAUSED,
            )
            s.add(c)
            s.flush()
            ends.append(c.id)
        p = Pipeline(
            id=uuid.uuid4(),
            tenant_id=t.id,
            name="p",
            source_config_id=ends[0],
            destination_config_id=ends[1],
            stream="orders",
            read_strategy=ReadStrategy.FULL_LOAD,
            primary_key_columns=["id"],
            write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE,
            schedule_type=ScheduleType.SLA_DRIVEN,
            schedule_config={"sla_seconds": 3600, "min_interval_seconds": 60},
            status=PipelineStatus.ACTIVE,
        )
        s.add(p)
        s.commit()
        return t.id, ends, p.id


def test_two_connections_resumed_at_once_still_start_their_pipelines_sla(pg_config):
    # Each resume saw the other connection still paused, uncommitted, and took the pipeline as
    # still held: neither moved its sla_since, and the next SLA check counted the whole window as
    # lateness (Copilot's review of #485). A resume now locks the pipelines it frees before it
    # reads who else holds them, so the second sees the first.
    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    Base.metadata.create_all(engine)
    missed = []
    for _ in range(15):
        tenant_id, ends, pipeline_id = _seed(engine)
        actor = Principal(
            kind="user",
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            name="admin",
            permissions=frozenset({"connections:use", "connections:update"}),
        )
        barrier = threading.Barrier(2)
        errors: list[BaseException] = []

        def resume(connection_id, barrier=barrier, actor=actor, errors=errors):
            try:
                with Session(engine) as s:
                    barrier.wait(timeout=30)
                    connections_service.set_status(s, actor, connection_id, "resume")
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=resume, args=(c,)) for c in ends]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        assert not any(t.is_alive() for t in threads)
        assert errors == []
        with Session(engine) as s:
            assert [s.get(Connection, c).status for c in ends] == [ConnectionStatus.ACTIVE] * 2
            if s.get(Pipeline, pipeline_id).sla_since is None:
                missed.append(pipeline_id)

    assert missed == [], f"{len(missed)} of 15 pipelines kept an SLA start from before the hold"
    engine.dispose()
