import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import sqlalchemy as sa

from dataroute.connectors.base import BaseSource, SchemaChanges, SourceSchema, WriteResult
from dataroute.db.models.connection import Connection
from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.run_claim import RunClaim
from dataroute.enums import DeleteStrategy, PipelineStatus, ReadStrategy, RunStatus, ScheduleType, WriteMode
from dataroute.records import Record
from dataroute.worker.executor import RunExecutor

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


class _FindingSource(BaseSource):
    # A source with a place to find what changed (as a Blob Storage folder's place in the change
    # feed): it keeps the place each discover was given, and hands back the next one.
    name = "fake"
    display_name = "Fake"
    supported_strategies = [ReadStrategy.INCREMENTAL, ReadStrategy.FULL_LOAD]
    namespace_key = None
    read_schema = {}
    read_options = {}
    config_schema = {"type": "object", "properties": {}}

    def __init__(self, places):
        super().__init__()
        self.places = list(places)
        self.given = []
        self.given_to_extract = []

    def connect(self, config):
        pass

    def discover(self, stream):
        self.given.append(self.discovery_position)
        return SourceSchema(
            stream=stream, columns={"id": "integer", "updated_at": "timestamp with time zone"}, not_null={"id", "updated_at"},
        )

    def extract(self, stream, state):
        self.given_to_extract.append(self.discovery_position)
        yield Record(stream=stream, data={"id": 1, "updated_at": T0}, extracted_at=datetime.now(timezone.utc))

    def discovery_checkpoint(self):
        return self.places.pop(0) if self.places else None

    def has_unique_key(self, stream, columns):
        return True

    def close(self):
        pass


def _dst(refill=None):
    dst = MagicMock()
    dst.supported_write_modes = [WriteMode.APPEND, WriteMode.MERGE, WriteMode.REPLACE]
    dst.supported_delete_strategies = [DeleteStrategy.IGNORE]
    dst.namespace_key = None
    dst.namespace_creatable = False
    dst.target_schema = {}
    dst.prepare_staging_table.return_value = SchemaChanges(refill=refill or [])
    dst.merge_to_final.side_effect = lambda *a, **kw: WriteResult(records_written=0, records_skipped=0, bytes_written=0)
    return dst


def _pipeline(session, tenant):
    sc = Connection(is_source=True, id=uuid.uuid4(), tenant_id=tenant.id, name="s", connector="fake", config={})
    dc = Connection(is_destination=True, id=uuid.uuid4(), tenant_id=tenant.id, name="d", connector="fake", config={})
    session.add_all([sc, dc])
    session.flush()
    p = Pipeline(
        id=uuid.uuid4(), tenant_id=tenant.id, name="found", source_config_id=sc.id, destination_config_id=dc.id,
        stream="users", read_strategy=ReadStrategy.INCREMENTAL, primary_key_columns=["id"],
        write_mode=WriteMode.MERGE, delete_strategy=DeleteStrategy.IGNORE,
        read_config={"cursor_column": "updated_at"}, schedule_type=ScheduleType.MANUAL, status=PipelineStatus.ACTIVE,
    )
    session.add(p)
    session.commit()
    return p


def _run_once(session, pipeline, source, dst=None, queued_at=None):
    run = PipelineRun(
        id=uuid.uuid4(), tenant_id=pipeline.tenant_id, pipeline_id=pipeline.id, status=RunStatus.CLAIMED,
        queued_at=queued_at or datetime.now(timezone.utc), worker_id="w0", claim_token=uuid.uuid4(),
    )
    session.add(run)
    session.commit()
    session.add(RunClaim(run_id=run.id, worker_id="w0"))
    session.commit()
    registry = MagicMock()
    registry.get_source.return_value = source
    registry.get_destination.return_value = dst or _dst()
    RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=3).execute(run.id)
    session.refresh(run)
    session.refresh(pipeline)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    return run


PLACE_1 = {"from": "2026-01-01T00:00:00+00:00", "columns": {"id": "integer"}}
PLACE_2 = {"from": "2026-01-01T01:00:00+00:00", "columns": {"id": "integer"}}


def test_a_run_s_place_is_kept_beside_its_watermark_and_given_to_the_next_run(session, tenant):
    pipeline = _pipeline(session, tenant)
    source = _FindingSource([PLACE_1, PLACE_2])
    first = _run_once(session, pipeline, source)
    assert first.checkpoint_data["discovery"] == PLACE_1
    assert first.checkpoint_data["cursor_value"] == T0.isoformat()
    second = _run_once(session, pipeline, source)
    assert source.given == [None, PLACE_1]
    assert second.checkpoint_data["discovery"] == PLACE_2


def test_a_source_without_a_place_keeps_a_plain_watermark(session, tenant):
    run = _run_once(session, _pipeline(session, tenant), _FindingSource([]))
    assert "discovery" not in run.checkpoint_data


def test_a_restart_starts_without_the_place(session, tenant):
    # As a CDC restart re-snapshots: the source finds its files as on a first run.
    pipeline = _pipeline(session, tenant)
    source = _FindingSource([PLACE_1, PLACE_2])
    _run_once(session, pipeline, source)
    session.execute(
        sa.update(Pipeline).where(Pipeline.id == pipeline.id)
        .values(restart_from={"from": "start"}, restart_id=uuid.uuid4())
    )
    session.commit()
    _run_once(session, pipeline, source)
    assert source.given == [None, None]


def test_a_new_cursor_column_starts_without_the_place(session, tenant):
    pipeline = _pipeline(session, tenant)
    source = _FindingSource([PLACE_1, PLACE_2])
    _run_once(session, pipeline, source)
    session.execute(
        sa.update(Pipeline).where(Pipeline.id == pipeline.id).values(read_config={"cursor_column": "id"})
    )
    session.commit()
    _run_once(session, pipeline, source)
    assert source.given == [None, None]


def test_a_refill_reads_without_the_place(session, tenant):
    # A rebuilt column is filled by a full read: the place goes once the destination says so.
    pipeline = _pipeline(session, tenant)
    source = _FindingSource([PLACE_1, PLACE_2])
    _run_once(session, pipeline, source)
    _run_once(session, pipeline, source, dst=_dst(refill=["id"]))
    assert source.given == [None, PLACE_1]
    assert source.given_to_extract == [None, None]


def test_the_place_waits_for_a_run_that_succeeds(session, tenant):
    # Committed with the run's SUCCEEDED, as the watermark is: a failed run leaves the last one.
    pipeline = _pipeline(session, tenant)
    source = _FindingSource([PLACE_1, PLACE_2, {"from": "2026-01-01T02:00:00+00:00", "columns": {}}])
    _run_once(session, pipeline, source)
    failing = _dst()
    failing.merge_to_final.side_effect = ConnectionError("lost")
    run = PipelineRun(
        id=uuid.uuid4(), tenant_id=pipeline.tenant_id, pipeline_id=pipeline.id, status=RunStatus.CLAIMED,
        queued_at=datetime.now(timezone.utc) + timedelta(seconds=1), worker_id="w0", claim_token=uuid.uuid4(),
    )
    session.add(run)
    session.commit()
    session.add(RunClaim(run_id=run.id, worker_id="w0"))
    session.commit()
    registry = MagicMock()
    registry.get_source.return_value = source
    registry.get_destination.return_value = failing
    RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=3).execute(run.id)
    session.refresh(run)
    assert run.status == RunStatus.FAILED
    assert run.checkpoint_data is None
    _run_once(session, pipeline, source)
    assert source.given[-1] == PLACE_1


def test_only_the_latest_checkpoint_keeps_its_place(session, tenant):
    # Nothing reads an older one's: a Blob Storage folder's lists the files of the last 10 minutes,
    # and kept on every run it grew the runs table by the folder's file rate (#205).
    pipeline = _pipeline(session, tenant)
    source = _FindingSource([PLACE_1, PLACE_2, PLACE_1])
    first = _run_once(session, pipeline, source)
    second = _run_once(session, pipeline, source)
    session.refresh(first)
    assert "discovery" not in first.checkpoint_data
    assert first.checkpoint_data["cursor_value"] == T0.isoformat()
    assert second.checkpoint_data["discovery"] == PLACE_2
    third = _run_once(session, pipeline, source)
    session.refresh(second)
    assert "discovery" not in second.checkpoint_data
    assert third.checkpoint_data["discovery"] == PLACE_1
    assert source.given == [None, PLACE_1, PLACE_2]


def test_a_run_that_fails_leaves_the_last_place_whole(session, tenant):
    pipeline = _pipeline(session, tenant)
    source = _FindingSource([PLACE_1, PLACE_2])
    first = _run_once(session, pipeline, source)
    failing = _dst()
    failing.merge_to_final.side_effect = ConnectionError("lost")
    run = PipelineRun(
        id=uuid.uuid4(), tenant_id=pipeline.tenant_id, pipeline_id=pipeline.id, status=RunStatus.CLAIMED,
        queued_at=datetime.now(timezone.utc) + timedelta(seconds=1), worker_id="w0", claim_token=uuid.uuid4(),
    )
    session.add(run)
    session.commit()
    session.add(RunClaim(run_id=run.id, worker_id="w0"))
    session.commit()
    registry = MagicMock()
    registry.get_source.return_value = source
    registry.get_destination.return_value = failing
    RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=3).execute(run.id)
    session.refresh(first)
    assert first.checkpoint_data["discovery"] == PLACE_1


def test_a_run_without_the_place_drops_the_last_one_too(session, tenant):
    # A restart reads without it, and its own checkpoint is the latest from then on.
    pipeline = _pipeline(session, tenant)
    source = _FindingSource([PLACE_1, PLACE_2])
    first = _run_once(session, pipeline, source)
    session.execute(
        sa.update(Pipeline).where(Pipeline.id == pipeline.id)
        .values(restart_from={"from": "start"}, restart_id=uuid.uuid4())
    )
    session.commit()
    second = _run_once(session, pipeline, source)
    session.refresh(first)
    assert "discovery" not in first.checkpoint_data
    assert second.checkpoint_data["discovery"] == PLACE_2


def test_a_run_queued_before_the_latest_checkpoint_keeps_no_place_and_leaves_that_one_s(session, tenant):
    # The API and the scheduler stamp queued_at by their own clocks: a run can finish after one
    # queued later by the other clock, whose checkpoint the readers still take as the latest.
    pipeline = _pipeline(session, tenant)
    source = _FindingSource([PLACE_1, PLACE_2, PLACE_1, PLACE_2])
    now = datetime.now(timezone.utc)
    oldest = _run_once(session, pipeline, source, queued_at=now - timedelta(hours=2))
    latest = _run_once(session, pipeline, source, queued_at=now)
    behind = _run_once(session, pipeline, source, queued_at=now - timedelta(hours=1))
    session.refresh(latest)
    session.refresh(oldest)
    assert latest.checkpoint_data["discovery"] == PLACE_2
    assert "discovery" not in behind.checkpoint_data
    assert behind.checkpoint_data["cursor_value"] == T0.isoformat()
    assert "discovery" not in oldest.checkpoint_data
    # A run queued after them all takes the latest one's, and no other copy is left.
    newer = _run_once(session, pipeline, source, queued_at=now + timedelta(hours=1))
    for run in (oldest, latest, behind):
        session.refresh(run)
    assert newer.checkpoint_data["discovery"] == PLACE_2
    assert "discovery" not in latest.checkpoint_data
    assert source.given == [None, PLACE_1, PLACE_2, PLACE_2]


def test_a_checkpoint_without_a_place_drops_the_last_one_s(session, tenant):
    # The latest checkpoint is this run's whether or not the source gave it a place: the older
    # one's is then read by nothing.
    pipeline = _pipeline(session, tenant)
    source = _FindingSource([PLACE_1])
    first = _run_once(session, pipeline, source)
    second = _run_once(session, pipeline, source)
    session.refresh(first)
    assert "discovery" not in first.checkpoint_data
    assert "discovery" not in second.checkpoint_data


def test_a_run_that_loses_its_claim_leaves_the_last_place_whole(session, tenant):
    # Reclaimed while merging: its SUCCEEDED write is fenced on the old token and fails, and the
    # older checkpoint's place, dropped in that transaction, comes back with it.
    pipeline = _pipeline(session, tenant)
    source = _FindingSource([PLACE_1, PLACE_2])
    first = _run_once(session, pipeline, source)
    run = PipelineRun(
        id=uuid.uuid4(), tenant_id=pipeline.tenant_id, pipeline_id=pipeline.id, status=RunStatus.CLAIMED,
        queued_at=datetime.now(timezone.utc) + timedelta(seconds=1), worker_id="w0", claim_token=uuid.uuid4(),
    )
    session.add(run)
    session.commit()
    session.add(RunClaim(run_id=run.id, worker_id="w0"))
    session.commit()

    def reclaimed(*_, **__):
        session.execute(sa.update(PipelineRun).where(PipelineRun.id == run.id).values(claim_token=uuid.uuid4()))
        session.commit()
        return WriteResult(records_written=0, records_skipped=0, bytes_written=0)

    dst = _dst()
    dst.merge_to_final.side_effect = reclaimed
    registry = MagicMock()
    registry.get_source.return_value = source
    registry.get_destination.return_value = dst
    RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=3).execute(run.id)
    session.refresh(run)
    session.refresh(first)
    assert run.status != RunStatus.SUCCEEDED
    assert run.checkpoint_data is None
    assert first.checkpoint_data["discovery"] == PLACE_1
