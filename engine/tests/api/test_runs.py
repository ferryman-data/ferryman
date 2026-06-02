import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from dataroute.db.models.destination_config import DestinationConfig
from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.source_config import SourceConfig
from dataroute.enums import (
    DeleteStrategy,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    WriteMode,
)


def _login(client, user):
    client.post("/auth/login", json={"email": user.email, "password": user.password})


def _seed(api_engine, tenant_id):
    now = datetime.now(timezone.utc)
    with Session(api_engine) as s:
        sc = SourceConfig(id=uuid.uuid4(), tenant_id=tenant_id, name="s", connector="postgres", config={})
        dc = DestinationConfig(id=uuid.uuid4(), tenant_id=tenant_id, name="d", connector="postgres", config={})
        s.add_all([sc, dc])
        s.flush()
        p = Pipeline(
            id=uuid.uuid4(), tenant_id=tenant_id, name="p", source_config_id=sc.id,
            destination_config_id=dc.id, stream="orders", read_strategy=ReadStrategy.FULL_LOAD,
            primary_key_columns=["id"], write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE, schedule_type=ScheduleType.MANUAL,
            status=PipelineStatus.ACTIVE,
        )
        s.add(p)
        s.flush()
        old = PipelineRun(
            id=uuid.uuid4(), tenant_id=tenant_id, pipeline_id=p.id, status=RunStatus.SUCCEEDED,
            queued_at=now - timedelta(minutes=10), records_extracted=10, records_written=10,
        )
        recent = PipelineRun(
            id=uuid.uuid4(), tenant_id=tenant_id, pipeline_id=p.id, status=RunStatus.FAILED,
            queued_at=now, attempt=2, error_message="boom",
        )
        s.add_all([old, recent])
        s.commit()
        return str(p.id), str(old.id), str(recent.id)


def test_runs_require_auth(client):
    assert client.get("/runs").status_code == 401


def test_list_runs_tenant_scoped_and_ordered(client, user, api_engine):
    pid, old_id, recent_id = _seed(api_engine, user.tenant_id)
    _login(client, user)
    runs = client.get("/runs").json()
    assert [r["id"] for r in runs] == [recent_id, old_id]  # most recent first
    assert runs[0]["status"] == "FAILED"
    assert runs[0]["error_message"] == "boom"
    assert runs[0]["attempt"] == 2


def test_list_runs_status_filter(client, user, api_engine):
    pid, old_id, recent_id = _seed(api_engine, user.tenant_id)
    _login(client, user)
    failed = client.get("/runs?status=FAILED").json()
    assert [r["id"] for r in failed] == [recent_id]


def test_pipeline_runs(client, user, api_engine):
    pid, old_id, recent_id = _seed(api_engine, user.tenant_id)
    _login(client, user)
    runs = client.get(f"/pipelines/{pid}/runs").json()
    assert {r["id"] for r in runs} == {old_id, recent_id}
    assert client.get(f"/pipelines/{uuid.uuid4()}/runs").status_code == 404


def test_run_detail(client, user, api_engine):
    pid, old_id, recent_id = _seed(api_engine, user.tenant_id)
    _login(client, user)
    detail = client.get(f"/runs/{old_id}").json()
    assert detail["status"] == "SUCCEEDED"
    assert detail["records_written"] == 10
    assert client.get(f"/runs/{uuid.uuid4()}").status_code == 404
