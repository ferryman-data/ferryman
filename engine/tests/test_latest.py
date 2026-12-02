import uuid
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa

from ferryman.checkpoints import holds_checkpoint, latest_checkpoint
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.enums import DeleteStrategy, PipelineStatus, ReadStrategy, RunStatus, ScheduleType, WriteMode
from ferryman.latest import latest, latest_of_each, newest_first

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _pipeline(session, tenant, source_config, dest_config, name, moved_at=None) -> Pipeline:
    pipeline = Pipeline(
        tenant_id=tenant.id,
        name=name,
        source_config_id=source_config.id,
        destination_config_id=dest_config.id,
        stream="orders",
        read_strategy=ReadStrategy.INCREMENTAL,
        write_mode=WriteMode.MERGE,
        primary_key_columns=["id"],
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
        moved_at=moved_at,
    )
    session.add(pipeline)
    session.flush()
    return pipeline


def _run(session, pipeline, minutes, *, id=None, status=RunStatus.SUCCEEDED, checkpoint=None) -> PipelineRun:
    run = PipelineRun(
        id=id or uuid.uuid4(),
        tenant_id=pipeline.tenant_id,
        pipeline_id=pipeline.id,
        status=status,
        queued_at=T0 + timedelta(minutes=minutes),
    )
    if checkpoint is not None:
        run.checkpoint_data = checkpoint
    session.add(run)
    session.flush()
    return run


def test_the_latest_run_is_the_last_queued_and_a_tie_goes_to_the_higher_id(
    session, tenant, source_config, dest_config
):
    pipeline = _pipeline(session, tenant, source_config, dest_config, "p")
    _run(session, pipeline, 1)
    low = _run(session, pipeline, 2, id=uuid.UUID(int=1))
    high = _run(session, pipeline, 2, id=uuid.UUID(int=2))

    assert session.scalar(latest(PipelineRun, PipelineRun.pipeline_id == pipeline.id)).id == high.id
    ordered = session.scalars(sa.select(PipelineRun.id).order_by(*newest_first(PipelineRun))).all()
    assert ordered[:2] == [high.id, low.id]


def test_latest_takes_more_conditions_and_only_the_columns_named(session, tenant, source_config, dest_config):
    pipeline = _pipeline(session, tenant, source_config, dest_config, "p")
    done = _run(session, pipeline, 1)
    _run(session, pipeline, 2, status=RunStatus.FAILED)

    row = session.execute(
        latest(
            PipelineRun,
            PipelineRun.pipeline_id == pipeline.id,
            PipelineRun.status == RunStatus.SUCCEEDED,
            columns=(PipelineRun.id, PipelineRun.status),
        )
    ).one()
    assert tuple(row) == (done.id, RunStatus.SUCCEEDED)


def test_latest_of_each_finds_one_run_per_owner(session, tenant, source_config, dest_config):
    first = _pipeline(session, tenant, source_config, dest_config, "first")
    second = _pipeline(session, tenant, source_config, dest_config, "second")
    _pipeline(session, tenant, source_config, dest_config, "never run")
    _run(session, first, 1)
    newest_of_first = _run(session, first, 3)
    only_of_second = _run(session, second, 2)

    newest = latest_of_each(PipelineRun, PipelineRun.pipeline_id, Pipeline)
    found = session.scalars(sa.select(newest).select_from(Pipeline)).all()
    assert {i for i in found if i is not None} == {newest_of_first.id, only_of_second.id}


def test_the_latest_checkpoint_skips_runs_without_one_and_runs_before_a_move(
    session, tenant, source_config, dest_config
):
    pipeline = _pipeline(session, tenant, source_config, dest_config, "p", moved_at=T0 + timedelta(minutes=5))
    _run(session, pipeline, 1, checkpoint={"cursor_value": "before the move"})
    assert session.scalar(latest_checkpoint(pipeline.id, pipeline.moved_at)) is None

    kept = _run(session, pipeline, 6, checkpoint={"cursor_value": "after"})
    _run(session, pipeline, 7, status=RunStatus.FAILED)
    assert session.scalar(latest_checkpoint(pipeline.id, pipeline.moved_at)) == {"cursor_value": "after"}
    assert session.scalar(latest_checkpoint(pipeline.id, pipeline.moved_at, PipelineRun.id != kept.id)) is None

    across = latest_of_each(PipelineRun, PipelineRun.pipeline_id, Pipeline, *holds_checkpoint(Pipeline.moved_at))
    assert session.scalars(sa.select(across).select_from(Pipeline)).all() == [kept.id]
