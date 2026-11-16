import threading
import uuid
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Session

import ferryman.db.models  # noqa: F401  (registers every model)
from ferryman.api import pipelines as pipelines_service
from ferryman.api import restarts as restarts_service
from ferryman.api.schemas import RestartRequest
from ferryman.db.base import Base
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.tenant import Tenant
from ferryman.enums import (
    DeleteStrategy,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    WriteMode,
)


def _seed(engine):
    with Session(engine) as s:
        t = Tenant(id=uuid.uuid4(), name="t")
        conn = Connection(
            id=uuid.uuid4(), tenant_id=t.id, name="pg", connector="fake", config={}, is_source=True, is_destination=True
        )
        p = Pipeline(
            id=uuid.uuid4(),
            tenant_id=t.id,
            name="p",
            source_config_id=conn.id,
            destination_config_id=conn.id,
            stream="users",
            read_strategy=ReadStrategy.INCREMENTAL,
            read_config={"cursor_column": "u"},
            primary_key_columns=["id"],
            write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE,
            target_config={"table": "users_copy"},
            schedule_type=ScheduleType.MANUAL,
            status=PipelineStatus.ACTIVE,
        )
        retry = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=t.id,
            pipeline_id=p.id,
            status=RunStatus.QUEUED,
            attempt=2,
            scheduled_for=datetime.now(timezone.utc) + timedelta(hours=1),
        )
        for row in (t, conn, p, retry):
            s.add(row)
            s.flush()
        s.commit()
        return t.id, p.id


def test_a_delete_and_a_restart_cancel_a_waiting_retry_without_deadlocking(pg_config, mocker):
    # The delete canceled the waiting retry before its destination work, holding the run row while
    # it waited for the pipeline row; a restart holds the pipeline row and then cancels the same
    # retry: Postgres saw a deadlock and aborted one (Copilot's review of #170). The delete now
    # cancels it only under the pipeline's lock, as everything else does.
    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    Base.metadata.create_all(engine)
    tenant_id, pipeline_id = _seed(engine)

    holding, release = threading.Event(), threading.Event()

    def destination_work(*_args, **_kwargs):
        holding.set()
        assert release.wait(15), "the test never released the delete"
        return mocker.Mock()

    mocker.patch("ferryman.api.pipelines._connected_destination", side_effect=destination_work)
    mocker.patch("ferryman.api.pipelines.get_registry")
    outcome: dict = {}

    def delete():
        try:
            with Session(engine) as s:
                pipelines_service.delete_pipeline(s, None, tenant_id, pipeline_id)
        except BaseException as exc:  # reported through the assertions below
            outcome["delete"] = exc

    def restart():
        try:
            with Session(engine) as s:
                restarts_service.set_restart(
                    s, tenant_id, pipeline_id, RestartRequest.model_validate({"from": "start"})
                )
        except BaseException as exc:  # reported through the assertions below
            outcome["restart"] = exc

    deleter = threading.Thread(target=delete)
    deleter.start()
    restarter = threading.Thread(target=restart)
    try:
        assert holding.wait(15), outcome
        restarter.start()
        restarter.join(5)
    finally:
        release.set()
        deleter.join(15)
        if restarter.is_alive() or restarter.ident is not None:
            restarter.join(15)

    assert "delete" not in outcome, outcome.get("delete")
    assert "restart" not in outcome, outcome.get("restart")
    with Session(engine) as s:
        assert s.get(Pipeline, pipeline_id) is None
    engine.dispose()
