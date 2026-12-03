import pytest

from ferryman.connectors.base import FIRST_SEEN_AT, RUN_ID
from ferryman.connectors.destinations.azure_sql import AzureSqlDestination
from ferryman.connectors.destinations.snowflake import SnowflakeDestination
from ferryman.connectors.warehouse import WarehouseDestination
from ferryman.enums import DeleteStrategy

RUN = "0b0e2a54-6a0e-4b62-9d5e-0e3a6a0c9a11"


def test_the_two_warehouses_share_the_base():
    assert issubclass(AzureSqlDestination, WarehouseDestination)
    assert issubclass(SnowflakeDestination, WarehouseDestination)


def test_a_key_is_matched_in_each_database_s_own_quoting():
    assert AzureSqlDestination()._match(["id", "a]b"]) == "f.[id] = l.[id] AND f.[a]]b] = l.[a]]b]"
    assert SnowflakeDestination()._match(["id", 'a"b'], "t", "s") == 't."id" = s."id" AND t."a""b" = s."a""b"'


def test_no_lineage_is_written_unless_the_pipeline_chose_it():
    d = AzureSqlDestination()
    assert d._lineage() == []
    assert d._lineage_insert() == ("", "")


def test_the_run_id_is_written_wherever_a_row_is_and_first_seen_only_on_insert():
    d = AzureSqlDestination(curated_columns=frozenset({RUN_ID, FIRST_SEEN_AT}), run_id=RUN)
    assert d._lineage() == [
        ("_run_id", f"CONVERT(uniqueidentifier, '{RUN}')", True),
        ("_first_seen_at", "l._dr_ts", False),
    ]
    assert d._lineage_insert() == (
        ", [_run_id], [_first_seen_at]",
        f", CONVERT(uniqueidentifier, '{RUN}'), l._dr_ts",
    )
    s = SnowflakeDestination(curated_columns=frozenset({RUN_ID}), run_id=RUN)
    assert [(v, rewritten) for _, v, rewritten in s._lineage()] == [(f"'{RUN}'", True)]


def test_a_run_with_no_id_writes_null_and_one_that_is_no_uuid_is_refused():
    assert AzureSqlDestination(curated_columns=frozenset({RUN_ID}))._lineage()[0][1] == "NULL"
    with pytest.raises(ValueError):
        SnowflakeDestination(curated_columns=frozenset({RUN_ID}), run_id="x' OR 1=1 --")._lineage()


def test_a_change_batch_applies_deletes_only_under_a_strategy_that_deletes():
    not_truncate = "(_dr_operation IS NULL OR _dr_operation <> 'TRUNCATE')"
    f = WarehouseDestination._change_filter
    assert f(DeleteStrategy.HARD_DELETE, None) == not_truncate
    assert f(DeleteStrategy.SOFT_DELETE, 7) == f"{not_truncate} AND _dr_seq > 7"
    assert f(DeleteStrategy.IGNORE, 7) == f"{not_truncate} AND (_dr_operation IS NULL OR _dr_operation <> 'DELETE')"


def test_a_rebuilt_column_is_filled_only_where_it_is_null():
    d = AzureSqlDestination()
    assert d._refill_clauses(["a", "gone", "id"], ["id", "a", "b"], ["id"]) == (
        "[a] = COALESCE(f.[a], l.[a])",
        "(f.[a] IS NULL AND l.[a] IS NOT NULL)",
    )
    assert d._refill_clauses(["id"], ["id", "a"], ["id"]) is None
    assert d._refill_clauses([], ["id", "a"], ["id"]) is None
