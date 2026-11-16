import threading
import uuid

import sqlalchemy as sa
from cryptography.fernet import Fernet
from sqlalchemy.orm import Session

import ferryman.db.models  # noqa: F401  (registers every model)
from ferryman.api import connections as connections_service
from ferryman.api.principal import Principal
from ferryman.api.schemas import ConnectionUpdate
from ferryman.db.base import Base
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.tenant import Tenant
from ferryman.enums import DeleteStrategy, PipelineStatus, ReadStrategy, ScheduleType, WriteMode
from ferryman.secrets import build_fernet

_CONFIG = {"host": "h", "dbname": "dw", "user": "u"}


def _seed(engine):
    with Session(engine) as s:
        t = Tenant(id=uuid.uuid4(), name="t")
        sc = Connection(
            is_source=True,
            id=uuid.uuid4(),
            tenant_id=t.id,
            name="s",
            connector="postgres",
            config={**_CONFIG, "dbname": "d"},
        )
        dc = Connection(
            is_destination=True, id=uuid.uuid4(), tenant_id=t.id, name="d", connector="postgres", config=_CONFIG
        )
        p = Pipeline(
            id=uuid.uuid4(),
            tenant_id=t.id,
            name="p",
            source_config_id=sc.id,
            destination_config_id=dc.id,
            stream="orders",
            read_strategy=ReadStrategy.FULL_LOAD,
            primary_key_columns=["id"],
            write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE,
            schedule_type=ScheduleType.MANUAL,
            status=PipelineStatus.ACTIVE,
        )
        for row in (t, sc, dc, p):
            s.add(row)
            s.flush()
        s.commit()
        return t.id, dc.id, p.id


def test_a_move_waits_for_a_strategy_edit_and_restarts_what_it_made_incremental(pg_config):
    # The move read the pipeline as FULL_LOAD, so didn't restart it, while an edit made it INCREMENTAL
    # and committed first: its first run then read only past an old-place watermark, or a restart
    # from an old-place run the edit made room for (#165). The move now locks the pipelines it
    # moves before deciding which restart, so it waits for the edit and restarts what it sees.
    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    Base.metadata.create_all(engine)
    tenant_id, dst_id, pipeline_id = _seed(engine)
    actor = Principal(
        kind="user",
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        name="admin",
        permissions=frozenset({"connections:use", "connections:update", "pipelines:update"}),
    )
    payload = ConnectionUpdate(name="d", config={**_CONFIG, "host": "elsewhere", "password": "s3cret"})
    fernet = build_fernet(Fernet.generate_key().decode())

    edit = Session(engine)
    row = edit.get(Pipeline, pipeline_id, with_for_update=True)
    row.read_strategy = ReadStrategy.INCREMENTAL
    row.read_config = {"cursor_column": "updated_at"}
    edit.flush()

    outcome: dict = {}

    def move():
        try:
            with Session(engine) as s:
                outcome["result"] = connections_service.update_connection(s, fernet, actor, dst_id, payload)
        except BaseException as exc:  # reported through the assertions below
            outcome["error"] = exc

    mover = threading.Thread(target=move)
    mover.start()
    try:
        mover.join(1.5)
        waited = mover.is_alive()
        edit.commit()
    finally:
        # Always, so a failure here leaves no transaction holding the row for the next test's reset.
        edit.close()
        mover.join(15)
    assert waited, f"the move didn't wait for the edit's lock: {outcome}"

    assert "error" not in outcome, outcome.get("error")
    assert [p["name"] for p in outcome["result"]["restarted"]] == ["p"]
    with Session(engine) as s:
        p = s.get(Pipeline, pipeline_id)
        assert (p.read_strategy, (p.restart_from or {}).get("because")) == (ReadStrategy.INCREMENTAL, "connection")
        assert p.moved_at is not None
    engine.dispose()


def test_a_move_s_lock_does_not_hold_up_a_run_being_queued(pg_config):
    # A run's insert checks its pipeline's foreign key with KEY SHARE. Under FOR UPDATE the
    # scheduler's insert waited for the move, then kept the queued_at it took before waiting,
    # earlier than moved_at, for a run that read the new place: its checkpoint was discarded and a
    # MANUAL capped pipeline lost its continuation (Copilot's review of #165).
    from datetime import datetime, timezone

    from ferryman.db.models.pipeline_run import PipelineRun
    from ferryman.enums import RunStatus

    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    Base.metadata.create_all(engine)
    tenant_id, _, pipeline_id = _seed(engine)

    move = Session(engine)
    outcome: dict = {}

    def queue():
        try:
            with Session(engine) as s:
                s.add(
                    PipelineRun(
                        id=uuid.uuid4(),
                        tenant_id=tenant_id,
                        pipeline_id=pipeline_id,
                        status=RunStatus.QUEUED,
                        queued_at=datetime.now(timezone.utc),
                    )
                )
                s.commit()
                outcome["queued"] = True
        except BaseException as exc:  # reported through the assertion below
            outcome["error"] = exc

    queuer = threading.Thread(target=queue)
    try:
        connections_service._lock_pipelines(move, [move.get(Pipeline, pipeline_id)])
        queuer.start()
        queuer.join(5)
        queued = outcome.get("queued", False)
    finally:
        # Always, so a failure here leaves no transaction holding the row for the next test's reset.
        move.rollback()
        move.close()
        if queuer.is_alive():
            queuer.join(15)
    assert queued, f"the run's insert waited for the move's lock: {outcome}"
    engine.dispose()
