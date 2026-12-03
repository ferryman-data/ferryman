from collections.abc import Iterator
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from ferryman.connectors import base
from ferryman.connectors.base import BaseDestination, BaseSource, SourceSchema, WriteResult, close_quietly
from ferryman.enums import DeleteStrategy, ReadStrategy, TypeChangePolicy, WriteMode
from ferryman.errors import PipelineConfigError
from ferryman.records import Record


class ConcreteSource(BaseSource):
    name = "test_source"
    supported_strategies = [ReadStrategy.FULL_LOAD]
    config_schema = {"type": "object", "properties": {"host": {"type": "string"}}}

    def connect(self, config: dict) -> None:
        pass

    def discover(self, stream: str) -> SourceSchema:
        return SourceSchema(stream=stream, columns={"id": "integer", "name": "varchar"})

    def extract(self, stream: str, state: dict | None) -> Iterator[Record]:
        yield Record(
            stream=stream,
            data={"id": 1, "name": "Alice"},
            extracted_at=datetime.now(timezone.utc),
        )

    def close(self) -> None:
        pass


class ConcreteDestination(BaseDestination):
    name = "test_dest"
    supported_write_modes = [WriteMode.MERGE]
    supported_delete_strategies = [DeleteStrategy.IGNORE]
    config_schema = {"type": "object", "properties": {"host": {"type": "string"}}}

    def connect(self, config: dict) -> None:
        pass

    def prepare_staging_table(
        self, staging_table: str, stream: str, current_schema: SourceSchema, primary_key_columns: list[str]
    ) -> None:
        pass

    def write_staging(self, staging_table: str, records: Iterator[Record]) -> None:
        pass

    def merge_to_final(self, staging_table, stream, primary_key_columns, write_mode, delete_strategy) -> WriteResult:
        return WriteResult(records_written=1, records_skipped=0)

    def apply_changes(self, staging_table, stream, primary_key_columns, delete_strategy) -> WriteResult:
        return WriteResult(records_written=1, records_skipped=0)

    def cleanup_stale_staging_tables(self, active_pipeline_ids: list[str]) -> int:
        return 0

    def close(self) -> None:
        pass


def test_base_source_cannot_be_instantiated():
    with pytest.raises(TypeError):
        BaseSource()


def test_base_destination_cannot_be_instantiated():
    with pytest.raises(TypeError):
        BaseDestination()


def test_concrete_source_extract():
    src = ConcreteSource()
    records = list(src.extract("users", None))
    assert len(records) == 1
    assert records[0].data == {"id": 1, "name": "Alice"}


def test_a_source_has_no_namespace_unless_it_declares_one():
    src = ConcreteSource()
    assert src.namespace_key is None
    assert src.namespace_label == ""
    assert src.default_namespace is None
    assert src.list_namespaces() == []


def test_a_destination_has_no_namespace_or_target_settings_unless_it_declares_them():
    dst = ConcreteDestination()
    assert dst.namespace_key is None
    assert dst.namespace_label == ""
    assert dst.default_namespace is None
    assert dst.namespace_creatable is False
    assert dst.target_schema == {}
    assert dst.list_namespaces() == []


def test_namespace_access_connects_like_any_other_connect_unless_a_destination_says_otherwise():
    dst = ConcreteDestination()
    seen = []
    dst.connect = lambda config: seen.append(config)
    dst.connect_for_namespaces({"host": "h"})
    assert seen == [{"host": "h"}]


def test_a_destination_has_no_name_limit_unless_it_declares_one():
    assert ConcreteDestination().max_name_bytes is None


def test_a_destination_that_cannot_create_a_namespace_says_so():
    with pytest.raises(PipelineConfigError, match="cannot create"):
        ConcreteDestination().create_namespace("x")


def test_a_source_schema_has_no_primary_key_unless_the_source_reports_one():
    assert SourceSchema(stream="t", columns={"id": "integer"}).primary_key == []


def test_source_schema_fields():
    schema = SourceSchema(stream="orders", columns={"id": "integer", "total": "numeric"})
    assert schema.stream == "orders"
    assert "id" in schema.columns


def test_write_result_fields():
    wr = WriteResult(records_written=10, records_skipped=2)
    assert wr.records_written == 10
    assert wr.records_skipped == 2


def test_secret_fields_from_schema():
    schema = {
        "properties": {
            "host": {"type": "string"},
            "password": {"type": "string", "x-secret": True},
        }
    }
    src = ConcreteSource()
    src.config_schema = schema
    secret_fields = [k for k, v in schema["properties"].items() if v.get("x-secret")]
    assert secret_fields == ["password"]


def test_destination_drop_methods_default_to_not_implemented():
    dest = ConcreteDestination()
    with pytest.raises(NotImplementedError):
        dest.drop_final_table("users")
    with pytest.raises(NotImplementedError):
        dest.drop_staging_table("_dr_staging_x")


def test_close_quietly_swallows_a_failed_close_and_takes_none():
    connector = MagicMock()
    connector.close.side_effect = RuntimeError("gone")
    close_quietly(connector)
    connector.close.assert_called_once()
    close_quietly(None)


def test_a_kept_name_is_dated_numbered_and_cut_by_its_destination():
    from datetime import date

    from ferryman.connectors.base import kept_name

    day = date(2026, 10, 28)
    assert kept_name("price", set(), day=day) == "price_before_20261028"
    assert kept_name("price", {"price_before_20261028"}, day=day) == "price_before_20261028_2"
    assert kept_name("PRICE", set(), day=day, upper=True) == "PRICE_BEFORE_20261028"
    assert (
        kept_name("abcdefgh", set(), lambda column, tail: column[: 20 - len(tail)], day=day) == "abcd_before_20261028"
    )


def test_a_write_removes_rows_under_replace_or_a_delete_strategy_and_marks_them_only_under_soft_delete():
    assert base.removes_rows(WriteMode.REPLACE, DeleteStrategy.IGNORE)
    assert base.removes_rows(WriteMode.MERGE, DeleteStrategy.HARD_DELETE)
    assert base.removes_rows(WriteMode.MERGE, DeleteStrategy.SOFT_DELETE)
    assert not base.removes_rows(WriteMode.MERGE, DeleteStrategy.IGNORE)
    assert not base.removes_rows(WriteMode.APPEND, DeleteStrategy.IGNORE)
    assert base.marks_rows(WriteMode.MERGE, DeleteStrategy.SOFT_DELETE)
    assert not base.marks_rows(WriteMode.REPLACE, DeleteStrategy.SOFT_DELETE)
    assert not base.marks_rows(WriteMode.MERGE, DeleteStrategy.HARD_DELETE)


def test_an_empty_snapshot_is_refused_only_onto_a_table_with_rows_and_is_retried():
    base.refuse_empty_snapshot(0, "public.orders")
    with pytest.raises(RuntimeError, match="refusing to remove the 3 rows in public.orders") as refused:
        base.refuse_empty_snapshot(3, "public.orders")
    assert not isinstance(refused.value, PipelineConfigError)


def test_a_rebuild_is_refused_unless_asked_for_and_always_for_a_key_column():
    base.refuse_rebuild("s.t.c", "integer", "text", TypeChangePolicy.REBUILD, in_key=False)
    with pytest.raises(PipelineConfigError, match=r"s\.t\.c: integer -> text \(not a safe widening\)"):
        base.refuse_rebuild("s.t.c", "integer", "text", TypeChangePolicy.STOP, in_key=False)
    with pytest.raises(PipelineConfigError, match="part of the primary key"):
        base.refuse_rebuild("s.t.c", "integer", "text", TypeChangePolicy.REBUILD, in_key=True)


def test_a_rebuild_s_marks_keep_the_words_stored_on_tables():
    assert base.REFILLING_MARK.startswith(base.REFILLING) and base.REFILLING == "DataRoute: refilling"
    mark = base.kept_mark("amount", "integer", "text")
    assert mark == "DataRoute: kept: the values of amount before its type changed from integer to text."
    assert mark.startswith(base.kept_mark_of("amount")) and mark.startswith(base.KEPT)


def test_a_merge_skips_what_it_staged_and_did_not_write():
    assert base.merged(staged=10, inserted=3, updated=2, deleted=4) == WriteResult(5, 5, 3, 2, 4)


def test_a_change_batch_takes_off_the_rows_its_delete_events_removed_and_never_goes_below_zero():
    assert base.changes_applied(staged=10, inserted=3, updated=2, removed=1, deleted=9) == WriteResult(5, 4, 3, 2, 9)
    assert base.changes_applied(staged=1, inserted=1, updated=1, removed=0, deleted=0).records_skipped == 0
