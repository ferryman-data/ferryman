import threading
import uuid
from datetime import datetime, timezone

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.orm import Session

from dataroute.api import pipelines as pipelines_service
from dataroute.db.base import Base
from dataroute.db.models.destination_config import DestinationConfig
from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_run import PipelineRun  # noqa: F401
from dataroute.db.models.run_claim import RunClaim  # noqa: F401
from dataroute.db.models.secret import Secret  # noqa: F401
from dataroute.db.models.source_config import SourceConfig
from dataroute.db.models.tenant import Tenant
from dataroute.db.models.user import User  # noqa: F401
from dataroute.enums import (
    DeleteStrategy, PipelineStatus, ReadStrategy, ScheduleType, WriteMode,
)


def _seed(engine):
    with Session(engine) as s:
        t = Tenant(id=uuid.uuid4(), name="t")
        sc = SourceConfig(id=uuid.uuid4(), tenant_id=t.id, name="s", connector="fake", config={})
        dc = DestinationConfig(id=uuid.uuid4(), tenant_id=t.id, name="d", connector="fake", config={})
        p = Pipeline(
            id=uuid.uuid4(), tenant_id=t.id, name="p", source_config_id=sc.id,
            destination_config_id=dc.id, stream="users", read_strategy=ReadStrategy.FULL_LOAD,
            primary_key_columns=["id"], write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE, schedule_type=ScheduleType.MANUAL,
            status=PipelineStatus.ACTIVE,
        )
        # In FK order: with no relationship() declared, add_all doesn't order the inserts.
        for row in (t, sc, dc, p):
            s.add(row)
            s.flush()
        s.commit()
        return t.id, p.id


def test_a_status_change_waits_for_a_delete_in_its_final_step(pg_config, mocker):
    # The final check and the delete used to be separate transactions: an `enable` landing
    # between them reopened a pipeline that was about to be deleted. The delete now holds the
    # pipeline row FOR UPDATE from its last check to its commit, and set_status takes the same
    # lock, so the enable waits and then finds the pipeline gone.
    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    Base.metadata.create_all(engine)
    tenant_id, pipeline_id = _seed(engine)

    mocker.patch("dataroute.api.pipelines._connected_destination", return_value=mocker.Mock())
    holding, release = threading.Event(), threading.Event()
    real_delete_rows = pipelines_service._delete_rows

    def hold_the_lock(session, row):
        holding.set()
        assert release.wait(15), "the test never released the delete"
        real_delete_rows(session, row)

    mocker.patch("dataroute.api.pipelines._delete_rows", side_effect=hold_the_lock)
    outcome: dict = {}

    def delete():
        try:
            with Session(engine) as s:
                pipelines_service.delete_pipeline(s, None, tenant_id, pipeline_id)
        except BaseException as exc:  # reported through the assertions below
            outcome["delete"] = exc

    def enable():
        try:
            with Session(engine) as s:
                pipelines_service.set_status(s, tenant_id, pipeline_id, "enable")
        except HTTPException as exc:
            outcome["enable"] = exc

    deleter = threading.Thread(target=delete)
    deleter.start()
    try:
        assert holding.wait(15), outcome
        enabler = threading.Thread(target=enable)
        enabler.start()
        enabler.join(1.5)
        assert enabler.is_alive(), "enable should be waiting on the pipeline row lock"
    finally:
        release.set()
        deleter.join(15)
    enabler.join(15)

    assert "delete" not in outcome, outcome.get("delete")
    assert not enabler.is_alive()
    assert outcome["enable"].status_code == 404
    with Session(engine) as s:
        assert s.get(Pipeline, pipeline_id) is None
    engine.dispose()
