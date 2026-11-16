import uuid
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ferryman.db.base import Base
from ferryman.db.models.audit import AuditEvent  # noqa: F401
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim  # noqa: F401
from ferryman.db.models.secret import Secret  # noqa: F401
from ferryman.db.models.tenant import Tenant
from ferryman.db.models.user import User  # noqa: F401
from ferryman.enums import (
    DeleteStrategy,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    WriteMode,
)
from ferryman.retention import purge_runs


def test_purge_keeps_the_latest_and_checkpoint_runs_on_postgres(pg_config):
    # SQLite compares uuids as text; Postgres as uuid. Two runs queued in the same instant are
    # ordered by id in both, the way executor._load_checkpoint and the scheduler order them.
    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    Base.metadata.create_all(engine)
    old = datetime.now(timezone.utc) - timedelta(days=200)
    with Session(engine) as s:
        t = Tenant(id=uuid.uuid4(), name="t")
        sc = Connection(is_source=True, id=uuid.uuid4(), tenant_id=t.id, name="s", connector="f", config={})
        dc = Connection(is_destination=True, id=uuid.uuid4(), tenant_id=t.id, name="d", connector="f", config={})
        p = Pipeline(
            id=uuid.uuid4(),
            tenant_id=t.id,
            name="p",
            source_config_id=sc.id,
            destination_config_id=dc.id,
            stream="t",
            read_strategy=ReadStrategy.INCREMENTAL,
            read_config={"cursor_column": "u"},
            primary_key_columns=["id"],
            write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE,
            schedule_type=ScheduleType.MANUAL,
            status=PipelineStatus.ACTIVE,
        )
        for row in (t, sc, dc, p):
            s.add(row)
            s.flush()
        lo, hi = sorted([uuid.uuid4(), uuid.uuid4()])
        for run_id, at, cp in (
            (uuid.uuid4(), old - timedelta(days=1), {"cursor_value": "1"}),
            (lo, old, {"cursor_value": "2"}),
            (hi, old, None),
        ):
            r = PipelineRun(
                id=run_id,
                pipeline_id=p.id,
                tenant_id=t.id,
                status=RunStatus.SUCCEEDED,
                queued_at=at,
            )
            if cp:
                r.checkpoint_data = cp
            s.add(r)
        s.commit()

        assert purge_runs(s, datetime.now(timezone.utc) - timedelta(days=90)) == 1

        assert set(s.scalars(sa.select(PipelineRun.id))) == {lo, hi}
