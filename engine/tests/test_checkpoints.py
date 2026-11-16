import uuid
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa

from ferryman.checkpoints import since_move
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.enums import RunStatus

NOW = datetime.now(timezone.utc)


def _pipeline(session, tenant, moved_at=None):
    sc = Connection(
        is_source=True, id=uuid.uuid4(), tenant_id=tenant.id, name=f"s-{uuid.uuid4()}", connector="postgres", config={}
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"d-{uuid.uuid4()}",
        connector="postgres",
        config={},
    )
    p = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"p-{uuid.uuid4()}",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="t",
        read_strategy="INCREMENTAL",
        primary_key_columns=["id"],
        read_config={"cursor_column": "u"},
        write_mode="MERGE",
        delete_strategy="IGNORE",
        schedule_type="MANUAL",
        status="ACTIVE",
        moved_at=moved_at,
    )
    for row in (sc, dc, p):
        session.add(row)
        session.flush()
    runs = []
    for hours_ago in (3, 1):
        r = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=p.id,
            status=RunStatus.SUCCEEDED,
            queued_at=NOW - timedelta(hours=hours_ago),
        )
        session.add(r)
        runs.append(r.id)
    session.flush()
    return p, runs


def test_only_runs_queued_since_the_move_count(session, tenant):
    moved, (before, after) = _pipeline(session, tenant, moved_at=NOW - timedelta(hours=2))
    never, both = _pipeline(session, tenant)
    session.commit()

    def runs(pipeline, condition):
        return set(session.scalars(sa.select(PipelineRun.id).where(PipelineRun.pipeline_id == pipeline.id, condition)))

    # Its own moved_at, as the executor and the API read it.
    assert runs(moved, since_move(moved.moved_at)) == {after}
    assert runs(never, since_move(never.moved_at)) == set(both)
    # The column, for retention's query across pipelines: one never moved keeps every run.
    joined = sa.select(PipelineRun.id).join(Pipeline, Pipeline.id == PipelineRun.pipeline_id)
    assert set(session.scalars(joined.where(since_move(Pipeline.moved_at)))) == {after, *both}
    assert before not in set(session.scalars(joined.where(since_move(Pipeline.moved_at))))
