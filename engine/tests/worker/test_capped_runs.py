import dataclasses
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from ferryman.connectors.base import BaseSource, SchemaChanges, SourceSchema
from ferryman.connectors.validation import validate_row_cap
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.enums import (
    DeleteStrategy,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    WriteMode,
)
from ferryman.errors import PipelineConfigError
from ferryman.records import Record
from ferryman.scheduler.evaluator import upcoming_run
from ferryman.worker.executor import RunExecutor
from tests.made import claimed_run
from tests.reads import state_of
from tests.worker.conftest import fake_destination, fake_registry

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


class _OrderedSource(BaseSource):
    # A source that reads as a capped read must: (cursor, key) order, strictly after "resume",
    # at most "row_limit" rows, and at the watermark only when "inclusive". It keeps every state
    # it was given.
    name = "fake"
    display_name = "Fake"
    supported_strategies = [ReadStrategy.INCREMENTAL, ReadStrategy.FULL_LOAD]
    namespace_key = None
    read_schema = {}
    config_schema = {"type": "object", "properties": {}}

    def __init__(self, rows):
        super().__init__()
        self.rows = rows
        self.states = []
        self._resume = None

    @classmethod
    def row_cap_problem(cls, read_options):
        return None

    def connect(self, config):
        pass

    def discover(self, stream):
        return SourceSchema(
            stream=stream,
            columns={"id": "integer", "updated_at": "timestamp with time zone"},
            not_null={"id", "updated_at"},
        )

    def extract(self, stream, state):
        state = state_of(state)
        self.states.append(dict(state or {}))
        rows = sorted(self.rows, key=lambda r: (r["updated_at"], r["id"]))
        resume = (state or {}).get("resume")
        if resume is not None:
            after = (datetime.fromisoformat(resume["cursor"]), resume["key"][0])
            rows = [r for r in rows if (r["updated_at"], r["id"]) > after]
        elif (state or {}).get("cursor_value") is not None:
            w = datetime.fromisoformat(state["cursor_value"])
            rows = (
                [r for r in rows if r["updated_at"] >= w]
                if state.get("inclusive")
                else [r for r in rows if r["updated_at"] > w]
            )
        limit = (state or {}).get("row_limit")
        if limit:
            rows = rows[:limit]
        self._resume = None
        if limit and len(rows) == limit:
            self._resume = {"cursor": rows[-1]["updated_at"], "key": [rows[-1]["id"]]}
        for r in rows:
            yield Record(stream=stream, data=dict(r), extracted_at=datetime.now(timezone.utc))

    def resume_position(self):
        return self._resume

    def has_unique_key(self, stream, columns):
        return True

    def close(self):
        pass


def _rows(n):
    # Two rows share each cursor value, so a chunk boundary falls inside a tie.
    return [{"id": i, "updated_at": T0 + timedelta(minutes=i // 2)} for i in range(n)]


def _pipeline(session, tenant, cap=4, schedule=ScheduleType.MANUAL, write_mode=WriteMode.MERGE):
    sc = Connection(is_source=True, id=uuid.uuid4(), tenant_id=tenant.id, name="s", connector="fake", config={})
    dc = Connection(is_destination=True, id=uuid.uuid4(), tenant_id=tenant.id, name="d", connector="fake", config={})
    session.add_all([sc, dc])
    session.flush()
    p = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="capped",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="users",
        read_strategy=ReadStrategy.INCREMENTAL,
        primary_key_columns=["id"],
        write_mode=write_mode,
        delete_strategy=DeleteStrategy.IGNORE,
        read_config={"cursor_column": "updated_at"},
        schedule_type=schedule,
        status=PipelineStatus.ACTIVE,
        max_rows_per_run=cap,
    )
    session.add(p)
    session.commit()
    return p


def _run_once(session, pipeline, source, dst=None):
    run = claimed_run(session, pipeline)
    registry = fake_registry(source, dst or fake_destination())
    RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=3).execute(run.id)
    session.refresh(run)
    session.refresh(pipeline)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    return run


def test_a_capped_pass_reads_every_row_once_in_chunks_and_carries_on_where_it_stopped(session, tenant):
    pipeline = _pipeline(session, tenant, cap=4)
    source = _OrderedSource(_rows(10))
    seen = []
    original = source.extract

    def recording(stream, state):
        for record in original(stream, state):
            seen.append(record.data["id"])
            yield record

    source.extract = recording
    first = _run_once(session, pipeline, source)
    assert first.records_extracted == 4
    assert first.checkpoint_data["resume"] == {"cursor": (T0 + timedelta(minutes=1)).isoformat(), "key": [3]}
    assert first.checkpoint_data["key_columns"] == ["id"]
    assert pipeline.backfill["rows"] == 4
    # The scheduler carries on at once, MANUAL as this pipeline is.
    assert upcoming_run(pipeline, first).kind == "continue"

    second = _run_once(session, pipeline, source)
    assert source.states[1]["resume"] == first.checkpoint_data["resume"]
    assert source.states[1]["row_limit"] == 4 and source.states[1]["key_columns"] == ["id"]
    assert pipeline.backfill["rows"] == 8

    third = _run_once(session, pipeline, source)
    assert third.records_extracted == 2
    # Read to the end: a plain watermark, no pass, and the schedule takes over again.
    assert "resume" not in third.checkpoint_data
    assert third.checkpoint_data["cursor_value"] == (T0 + timedelta(minutes=4)).isoformat()
    assert pipeline.backfill is None
    assert upcoming_run(pipeline, third) is None
    assert sorted(seen) == list(range(10)) and len(seen) == 10
    assert second.checkpoint_data["resume"]["key"] == [7]


def test_the_pass_count_carries_its_start_across_runs(session, tenant):
    pipeline = _pipeline(session, tenant, cap=3)
    source = _OrderedSource(_rows(7))
    first = _run_once(session, pipeline, source)
    since = pipeline.backfill["since"]
    _run_once(session, pipeline, source)
    assert pipeline.backfill == {"rows": 6, "since": since}
    assert datetime.fromisoformat(since).replace(tzinfo=timezone.utc) == first.queued_at.replace(tzinfo=timezone.utc)


def test_without_a_cap_nothing_is_capped_and_a_left_position_is_dropped(session, tenant):
    pipeline = _pipeline(session, tenant, cap=4)
    source = _OrderedSource(_rows(10))
    first = _run_once(session, pipeline, source)
    session.execute(sa.update(Pipeline).where(Pipeline.id == pipeline.id).values(max_rows_per_run=None))
    session.commit()
    second = _run_once(session, pipeline, source)
    state = source.states[1]
    assert "row_limit" not in state and "resume" not in state
    # The watermark of what the capped run read: it re-reads from there, and skips nothing.
    assert state["cursor_value"] == first.checkpoint_data["cursor_value"]
    assert second.records_extracted == 8
    assert pipeline.backfill is None


def test_a_position_on_another_key_is_no_position(session, tenant):
    pipeline = _pipeline(session, tenant, cap=4)
    source = _OrderedSource(_rows(10))
    _run_once(session, pipeline, source)
    session.execute(
        sa.update(Pipeline).where(Pipeline.id == pipeline.id).values(primary_key_columns=["id", "updated_at"])
    )
    session.commit()
    _run_once(session, pipeline, source)
    assert "resume" not in source.states[1]


def test_a_restart_starts_a_new_pass(session, tenant):
    pipeline = _pipeline(session, tenant, cap=4)
    source = _OrderedSource(_rows(10))
    _run_once(session, pipeline, source)
    _run_once(session, pipeline, source)
    session.execute(
        sa.update(Pipeline)
        .where(Pipeline.id == pipeline.id)
        .values(restart_from={"from": "start"}, restart_id=uuid.uuid4())
    )
    session.commit()
    run = _run_once(session, pipeline, source)
    assert "resume" not in source.states[2] and source.states[2]["cursor_value"] is None
    assert run.checkpoint_data["resume"]["key"] == [3]
    assert pipeline.backfill["rows"] == 4


def _reading(source):
    seen = []
    original = source.extract

    def recording(stream, state):
        for record in original(stream, state):
            seen.append(record.data["id"])
            yield record

    source.extract = recording
    return seen


def _run_to_the_end(session, pipeline, source):
    for _ in range(10):
        if "resume" not in _run_once(session, pipeline, source).checkpoint_data:
            return
    pytest.fail("the pass never reached the end")


# Under APPEND a watermark is read strictly past. A cap of 3 stops after id 2, inside the tie of
# ids 2 and 3 at minute 1: a run that doesn't carry on from that position must read at the
# watermark again, or id 3 is never read.


def test_removing_the_cap_mid_pass_reads_at_the_watermark_again_under_append(session, tenant):
    pipeline = _pipeline(session, tenant, cap=3, write_mode=WriteMode.APPEND)
    source = _OrderedSource(_rows(10))
    seen = _reading(source)
    _run_once(session, pipeline, source)
    session.execute(sa.update(Pipeline).where(Pipeline.id == pipeline.id).values(max_rows_per_run=None))
    session.commit()
    _run_once(session, pipeline, source)
    assert set(seen) == set(range(10))
    assert source.states[1]["inclusive"] is True


def test_a_new_key_mid_pass_reads_at_the_watermark_again_under_append(session, tenant):
    pipeline = _pipeline(session, tenant, cap=3, write_mode=WriteMode.APPEND)
    source = _OrderedSource(_rows(10))
    seen = _reading(source)
    _run_once(session, pipeline, source)
    session.execute(
        sa.update(Pipeline).where(Pipeline.id == pipeline.id).values(primary_key_columns=["id", "updated_at"])
    )
    session.commit()
    _run_to_the_end(session, pipeline, source)
    assert set(seen) == set(range(10))
    assert "resume" not in source.states[1] and source.states[1]["inclusive"] is True


def test_a_restart_from_a_part_that_stopped_inside_a_tie_reads_at_its_watermark_again(session, tenant):
    pipeline = _pipeline(session, tenant, cap=3, write_mode=WriteMode.APPEND)
    source = _OrderedSource(_rows(10))
    first = _run_once(session, pipeline, source)
    seen = _reading(source)
    restart = {
        "from": "run",
        "run_id": str(first.id),
        "cursor_column": "updated_at",
        "cursor_value": first.checkpoint_data["cursor_value"],
        "partial_watermark": True,
    }
    session.execute(
        sa.update(Pipeline).where(Pipeline.id == pipeline.id).values(restart_from=restart, restart_id=uuid.uuid4())
    )
    session.commit()
    _run_to_the_end(session, pipeline, source)
    assert set(seen) == set(range(2, 10))
    assert "resume" not in source.states[1] and source.states[1]["inclusive"] is True


def test_a_watermark_a_pass_read_to_the_end_is_still_read_strictly_past_under_append(session, tenant):
    pipeline = _pipeline(session, tenant, cap=3, write_mode=WriteMode.APPEND)
    source = _OrderedSource(_rows(4))
    _run_to_the_end(session, pipeline, source)
    session.execute(sa.update(Pipeline).where(Pipeline.id == pipeline.id).values(max_rows_per_run=None))
    session.commit()
    run = _run_once(session, pipeline, source)
    assert source.states[-1]["inclusive"] is False and run.records_extracted == 0


def test_a_refill_reads_in_full_uncapped(session, tenant):
    # Its destination clears the refill marker after the merge, which must have every row.
    pipeline = _pipeline(session, tenant, cap=4)
    source = _OrderedSource(_rows(10))
    _run_once(session, pipeline, source)
    run = _run_once(session, pipeline, source, dst=fake_destination(SchemaChanges(refill=["updated_at"])))
    state = source.states[1]
    assert "row_limit" not in state and "resume" not in state and state["cursor_value"] is None
    assert run.records_extracted == 10 and "resume" not in run.checkpoint_data
    assert pipeline.backfill is None


def test_continue_is_queued_only_after_a_run_that_stopped_at_its_cap():
    pipeline = SimpleNamespace(
        status=PipelineStatus.ACTIVE,
        schedule_type=ScheduleType.FIXED_INTERVAL,
        schedule_config={"interval_seconds": 3600},
        max_retries=2,
        retry_delay_seconds=60,
        created_at=T0,
        restart_id=None,
        moved_at=None,
        schedule_since=None,
        backfill=None,
    )
    done = T0 + timedelta(hours=1)
    stopped = SimpleNamespace(
        job_run_id=None,
        job_deleted=False,
        scheduled_for=None,
        status=RunStatus.SUCCEEDED,
        attempt=1,
        queued_at=T0,
        started_at=T0,
        completed_at=done,
        checkpoint_data={"cursor_value": "x", "resume": {"cursor": "x", "key": [1]}},
    )
    plan = upcoming_run(pipeline, stopped)
    assert (plan.kind, plan.at, plan.attempt) == ("continue", done, 1)
    finished = SimpleNamespace(**{**vars(stopped), "checkpoint_data": {"cursor_value": "x"}})
    assert upcoming_run(pipeline, finished).kind == "scheduled"
    paused = SimpleNamespace(**{**vars(pipeline), "status": PipelineStatus.PAUSED})
    assert upcoming_run(paused, stopped) is None
    # A failed chunk is a retry, from the last chunk that succeeded.
    failed = SimpleNamespace(**{**vars(stopped), "status": RunStatus.FAILED, "checkpoint_data": None})
    assert upcoming_run(pipeline, failed).kind == "retry"
    running = SimpleNamespace(**{**vars(stopped), "status": RunStatus.RUNNING})
    assert upcoming_run(pipeline, running) is None
    # A restart saved without "run now" waits for the schedule, as it does without a cap.
    restarting = SimpleNamespace(**{**vars(pipeline), "restart_id": uuid.uuid4()})
    assert upcoming_run(restarting, stopped).kind == "scheduled"
    # Nor a part from before the pipeline last moved (#161): the next run won't read its checkpoint,
    # so it waits for the schedule. A part queued since still carries on.
    moved = SimpleNamespace(**{**vars(pipeline), "moved_at": T0 + timedelta(minutes=30)})
    assert upcoming_run(moved, stopped).kind == "scheduled"
    moved_before = SimpleNamespace(**{**vars(pipeline), "moved_at": T0 - timedelta(minutes=30)})
    assert upcoming_run(moved_before, stopped).kind == "continue"


@pytest.mark.parametrize("strategy", [ReadStrategy.FULL_LOAD, ReadStrategy.CDC])
def test_a_cap_is_for_an_incremental_read_only(strategy):
    spec = SimpleNamespace(read_strategy=strategy, max_rows_per_run=10, read_config=None)
    with pytest.raises(PipelineConfigError, match="caps an INCREMENTAL read"):
        validate_row_cap(spec, _OrderedSource([]))


def test_a_source_that_cant_stop_at_a_row_count_is_refused():
    from ferryman.connectors.base import BaseSource

    class Plain(BaseSource):
        name = "plain"
        display_name = "Plain"
        supported_strategies = [ReadStrategy.INCREMENTAL]
        config_schema = {}

        def connect(self, config): ...
        def discover(self, stream): ...
        def extract(self, stream, state): ...
        def close(self): ...

    spec = SimpleNamespace(read_strategy=ReadStrategy.INCREMENTAL, max_rows_per_run=10, read_config=None)
    with pytest.raises(PipelineConfigError, match="Plain can't stop a read at a number of rows"):
        validate_row_cap(spec, Plain())
    validate_row_cap(SimpleNamespace(**{**vars(spec), "max_rows_per_run": None}), Plain())


def test_a_run_refuses_a_cap_its_source_cant_honor(session, tenant):
    pipeline = _pipeline(session, tenant, cap=4)
    source = _OrderedSource(_rows(3))
    source.row_cap_problem = lambda options: "Fake can't stop a read at a number of rows"
    run = claimed_run(session, pipeline)
    registry = fake_registry(source)
    RunExecutor(session=session, registry=registry, worker_id="w0").execute(run.id)
    session.refresh(run)
    assert run.status == RunStatus.CONFIG_ERROR and "can't stop a read" in run.error_message
    assert source.states == []


class _PartsSource(_OrderedSource):
    # A source that ends a read early by a rule of its own (a folder's files_per_run): two rows a
    # run while its state says it may, with no cap on the pipeline.
    reads_in_parts = True

    def extract(self, stream, state):
        if state is not None and state.parts:
            state = dataclasses.replace(state, row_limit=2)
        yield from super().extract(stream, state)
        self.states[-1].pop("row_limit", None)


def test_a_source_that_reads_in_parts_carries_on_without_a_row_cap(session, tenant):
    pipeline = _pipeline(session, tenant, cap=None)
    source = _PartsSource(_rows(5))
    first = _run_once(session, pipeline, source)
    assert source.states[0]["parts"] is True and source.states[0]["key_columns"] == ["id"]
    assert "row_limit" not in source.states[0] and "resume" not in source.states[0]
    assert first.records_extracted == 2
    assert first.checkpoint_data["resume"]["key"] == [1]
    # Followed at once, as a capped run that stopped at its cap is.
    assert upcoming_run(pipeline, first).kind == "continue"
    second = _run_once(session, pipeline, source)
    assert source.states[1]["resume"] == first.checkpoint_data["resume"]
    assert second.records_extracted == 2
    assert pipeline.backfill["rows"] == 4
    third = _run_once(session, pipeline, source)
    assert third.records_extracted == 1 and "resume" not in third.checkpoint_data
    assert pipeline.backfill is None and upcoming_run(pipeline, third) is None


def test_a_refill_of_a_source_that_reads_in_parts_reads_to_the_end(session, tenant):
    pipeline = _pipeline(session, tenant, cap=None)
    source = _PartsSource(_rows(5))
    _run_once(session, pipeline, source)
    run = _run_once(session, pipeline, source, dst=fake_destination(SchemaChanges(refill=["updated_at"])))
    assert "parts" not in source.states[1] and "resume" not in source.states[1]
    assert run.records_extracted == 5 and "resume" not in run.checkpoint_data


class _FeedSource(_OrderedSource):
    # A source whose change read ends early by a rule of its own (a container's documents_per_run):
    # two rows a run while its read says it may, its place and "resume" in its own checkpoint.
    supported_strategies = [ReadStrategy.CDC]
    reads_in_parts = True
    change_read_deletes = False
    remade = False

    def extract(self, stream, state):
        self.states.append(dataclasses.asdict(state))
        at = (state.checkpoint or {}).get("at", 0)
        rows = self.rows[at : at + 2] if state.parts else self.rows[at:]
        self._place = {"at": at + len(rows)}
        self._resume = None
        if at + len(rows) < len(self.rows):
            self._place["resume"] = {"range": 0}
            # A source may not take the place it was given: self.remade, a container made again.
            self._resume = {"carried_on": at > 0 and not self.remade}
        for r in rows:
            yield Record(stream=stream, data=dict(r), extracted_at=datetime.now(timezone.utc))

    def checkpoint(self):
        return self._place


def _feed_pipeline(session, tenant):
    pipeline = _pipeline(session, tenant, cap=None)
    pipeline.read_strategy = ReadStrategy.CDC
    pipeline.read_config = {}
    session.commit()
    return pipeline


def _feed_destination(changes=None):
    dst = fake_destination(changes)
    dst.apply_changes.return_value = dst.merge_to_final.return_value
    return dst


def test_a_change_read_that_ends_early_is_followed_at_once_from_its_place(session, tenant):
    pipeline = _feed_pipeline(session, tenant)
    source = _FeedSource(_rows(5))
    first = _run_once(session, pipeline, source, dst=_feed_destination())
    assert source.states[0]["parts"] is True and source.states[0]["checkpoint"] is None
    assert first.records_extracted == 2
    assert first.checkpoint_data == {"at": 2, "resume": {"range": 0}}
    assert pipeline.backfill["rows"] == 2
    assert upcoming_run(pipeline, first).kind == "continue"
    _run_once(session, pipeline, source, dst=_feed_destination())
    assert source.states[1]["checkpoint"] == first.checkpoint_data
    assert pipeline.backfill["rows"] == 4
    third = _run_once(session, pipeline, source, dst=_feed_destination())
    assert third.records_extracted == 1 and third.checkpoint_data == {"at": 5}
    assert pipeline.backfill is None and upcoming_run(pipeline, third) is None


def test_a_change_read_that_didnt_take_its_place_begins_a_new_pass(session, tenant):
    pipeline = _feed_pipeline(session, tenant)
    source = _FeedSource(_rows(9))
    _run_once(session, pipeline, source, dst=_feed_destination())
    _run_once(session, pipeline, source, dst=_feed_destination())
    assert pipeline.backfill["rows"] == 4
    source.remade = True
    run = _run_once(session, pipeline, source, dst=_feed_destination())
    assert pipeline.backfill == {"rows": 2, "since": run.queued_at.isoformat()}


def test_a_refill_of_a_change_read_in_parts_reads_to_the_end(session, tenant):
    pipeline = _feed_pipeline(session, tenant)
    source = _FeedSource(_rows(5))
    _run_once(session, pipeline, source, dst=_feed_destination())
    run = _run_once(session, pipeline, source, dst=_feed_destination(SchemaChanges(refill=["updated_at"])))
    assert source.states[1]["parts"] is False and source.states[1]["checkpoint"] is None
    assert run.records_extracted == 5 and run.checkpoint_data == {"at": 5}
    assert pipeline.backfill is None


def test_a_sources_own_cap_is_checked_with_the_row_cap():
    class Refusing(_OrderedSource):
        @classmethod
        def part_problem(cls, read_strategy, read_options):
            return f"no parts under {read_strategy.value} with {read_options}"

    spec = SimpleNamespace(
        max_rows_per_run=None, read_strategy=ReadStrategy.FULL_LOAD, read_config={"options": {"files_per_run": 2}}
    )
    with pytest.raises(PipelineConfigError, match="no parts under FULL_LOAD with {'files_per_run': 2}"):
        validate_row_cap(spec, Refusing([]))
    validate_row_cap(spec, _OrderedSource([]))
