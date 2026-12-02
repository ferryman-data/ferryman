import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock

from ferryman.connectors.base import BaseSource, SchemaChanges, SourceSchema
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.enums import DeleteStrategy, PipelineStatus, ReadStrategy, RunStatus, ScheduleType, WriteMode
from ferryman.records import Record
from ferryman.worker.executor import RunExecutor
from tests.worker.conftest import fake_destination

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
COLUMNS = {"id": "integer", "name": "text", "secret": "text", "updated_at": "timestamp with time zone"}


class _Source(BaseSource):
    name = "fake"
    display_name = "Fake"
    supported_strategies = [ReadStrategy.INCREMENTAL, ReadStrategy.FULL_LOAD]
    namespace_key = None
    read_schema = {}
    config_schema = {"type": "object", "properties": {}}

    def __init__(self, columns=COLUMNS):
        super().__init__()
        self.columns = columns

    def connect(self, config):
        pass

    def discover(self, stream):
        return SourceSchema(stream=stream, columns=dict(self.columns), not_null={"id", "updated_at"})

    def extract(self, stream, state):
        row = {"id": 1, "name": "a", "secret": "s", "updated_at": T0}
        yield Record(stream=stream, data={c: v for c, v in row.items() if c in self.columns}, extracted_at=T0)

    def has_unique_key(self, stream, columns):
        return True

    def close(self):
        pass


def _dst(not_in_source=()):
    # The records staged, to see which columns reached the destination.
    dst = fake_destination(SchemaChanges(not_in_source=list(not_in_source)))
    staged = []
    dst.write_staging.side_effect = lambda table, records: staged.extend(records)
    return dst, staged


def _run(session, tenant, read_config, source=None, dst=None, read_strategy=ReadStrategy.INCREMENTAL):
    sc = Connection(is_source=True, id=uuid.uuid4(), tenant_id=tenant.id, name="s", connector="fake", config={})
    dc = Connection(is_destination=True, id=uuid.uuid4(), tenant_id=tenant.id, name="d", connector="fake", config={})
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="chosen",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="users",
        read_strategy=read_strategy,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        read_config=read_config,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=pipeline.id,
        status=RunStatus.CLAIMED,
        queued_at=datetime.now(timezone.utc),
        worker_id="w0",
        claim_token=uuid.uuid4(),
    )
    session.add(run)
    session.commit()
    session.add(RunClaim(run_id=run.id, worker_id="w0"))
    session.commit()
    registry = MagicMock()
    registry.source_type.return_value = registry.get_source.return_value = source or _Source()
    registry.destination_type.return_value = registry.get_destination.return_value = dst
    RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=3).execute(run.id)
    session.refresh(run)
    session.refresh(pipeline)
    return run, pipeline


CHOSEN = {"cursor_column": "updated_at", "columns": ["id", "name", "updated_at"]}


def test_only_the_chosen_columns_are_staged(session, tenant):
    dst, staged = _dst()
    source = _Source()
    run, _ = _run(session, tenant, CHOSEN, source=source, dst=dst)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    # The source may read only these (the Postgres source selects them).
    assert source.copied_columns == ["id", "name", "updated_at"]
    staged_schema = dst.prepare_staging_table.call_args.args[2]
    assert list(staged_schema.columns) == ["id", "name", "updated_at"]
    assert staged_schema.not_null == {"id", "updated_at"}
    assert [r.data for r in staged] == [{"id": 1, "name": "a", "updated_at": T0}]


def test_every_column_is_copied_without_a_choice(session, tenant):
    dst, staged = _dst()
    source = _Source()
    run, _ = _run(session, tenant, {"cursor_column": "updated_at"}, source=source, dst=dst)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert source.copied_columns is None
    assert list(dst.prepare_staging_table.call_args.args[2].columns) == list(COLUMNS)
    assert staged[0].data["secret"] == "s"


def test_a_column_left_out_is_not_one_the_source_no_longer_has(session, tenant):
    # The destination still has it from before it was left out; the source does too.
    dst, _ = _dst(not_in_source=["secret"])
    run, pipeline = _run(session, tenant, CHOSEN, dst=dst)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert run.schema_changes is None
    assert pipeline.columns_not_in_source is None


def test_a_column_left_out_is_compared_by_the_name_the_destination_writes(session, tenant):
    # Snowflake's upper snake case: the table has SECRET for the source's secret.
    dst, _ = _dst(not_in_source=["SECRET"])
    dst.column_name.side_effect = lambda name: name.upper()
    run, pipeline = _run(session, tenant, CHOSEN, dst=dst)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert run.schema_changes is None
    assert pipeline.columns_not_in_source is None


def test_a_column_that_leaves_the_source_is_still_reported(session, tenant):
    source = _Source({c: t for c, t in COLUMNS.items() if c != "name"})
    dst, staged = _dst(not_in_source=["name", "secret"])
    run, pipeline = _run(session, tenant, CHOSEN, source=source, dst=dst)
    # The chosen columns it still has are copied, and only those are asked of the source.
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert source.copied_columns == ["id", "updated_at"]
    assert list(dst.prepare_staging_table.call_args.args[2].columns) == ["id", "updated_at"]
    assert run.schema_changes == [{"column": "name", "change": "no_longer_in_source"}]
    assert pipeline.columns_not_in_source == ["name"]


def test_a_choice_without_the_key_is_a_config_error(session, tenant):
    dst, _ = _dst()
    run, _ = _run(session, tenant, {"cursor_column": "updated_at", "columns": ["name", "updated_at"]}, dst=dst)
    assert run.status == RunStatus.CONFIG_ERROR
    assert "primary key column id is always copied" in run.error_message
    dst.prepare_staging_table.assert_not_called()


def test_a_full_load_needs_no_cursor_in_its_choice(session, tenant):
    dst, staged = _dst()
    run, _ = _run(session, tenant, {"columns": ["id", "name"]}, dst=dst, read_strategy=ReadStrategy.FULL_LOAD)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert [r.data for r in staged] == [{"id": 1, "name": "a"}]


LONG = "customer_shipping_address_line_two_as_entered_by_the_customer_at_checkout"


def test_a_copied_column_longer_than_the_destination_allows_is_a_config_error_before_any_table(session, tenant):
    # Checked on every run (#324): a source can grow such a column after the pipeline was made.
    dst, _ = _dst()
    dst.max_name_bytes = 63
    dst.name = "postgres"
    run, _ = _run(session, tenant, {"cursor_column": "updated_at"}, source=_Source({**COLUMNS, LONG: "text"}), dst=dst)
    assert run.status == RunStatus.CONFIG_ERROR
    assert "is 73 bytes; postgres allows 63" in run.error_message
    dst.prepare_staging_table.assert_not_called()


def test_a_long_column_left_out_is_no_problem(session, tenant):
    dst, _ = _dst()
    dst.max_name_bytes = 63
    run, _ = _run(session, tenant, CHOSEN, source=_Source({**COLUMNS, LONG: "text"}), dst=dst)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
