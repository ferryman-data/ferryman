import dataclasses
import traceback
from datetime import datetime, timezone
from decimal import Decimal

import psycopg2
import pytest

from ferryman.connectors.base import SourceSchema
from ferryman.connectors.destinations.postgres import PostgresDestination
from ferryman.enums import DeleteStrategy, Operation, ParameterType, TypeChangePolicy, WriteMode
from ferryman.errors import PipelineConfigError
from ferryman.parameters import Value
from ferryman.records import Record
from tests.made import made_with


@pytest.fixture(autouse=True)
def _soft_deleting(monkeypatch):
    # These tests were written against tables that have _deleted_at, which a destination now adds
    # only for a pipeline that soft-deletes (#450): every instance here writes it, unless a test
    # sets curated_columns itself. The rule per strategy is in test_destination_contract.py.
    made_with(monkeypatch, PostgresDestination, curated_columns=frozenset({"_deleted_at"}))


SCHEMA = SourceSchema(stream="users", columns={"id": "integer", "name": "text"})
STAGING = "_dr_staging_testpipeline"
PK = ["id"]


def _rec(rid, name, key=None, content_hash=None, operation=None):
    # key/content_hash kept as positional no-ops so existing call sites still read clearly.
    return Record(
        stream="users",
        data={"id": rid, "name": name},
        extracted_at=datetime.now(timezone.utc),
        operation=operation,
    )


def _exec(config, *statements):
    conn = psycopg2.connect(**config)
    conn.autocommit = True
    with conn.cursor() as cur:
        for stmt in statements:
            cur.execute(stmt)
    conn.close()


def _rows(config, sql):
    conn = psycopg2.connect(**config)
    with conn.cursor() as cur:
        cur.execute(sql)
        rows = cur.fetchall()
    conn.close()
    return rows


def _cols(config, table):
    return {
        r[0]
        for r in _rows(
            config,
            f"SELECT column_name FROM information_schema.columns WHERE table_name = '{table}'",
        )
    }


def _col_type(config, table, col):
    return _rows(
        config,
        "SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a "
        "JOIN pg_class c ON c.oid = a.attrelid "
        f"WHERE c.relname = '{table}' AND a.attname = '{col}'",
    )[0][0]


def _prepared_dest(pg_config, records, schema=SCHEMA, pk=PK):
    dest = PostgresDestination()
    dest.connect(pg_config)
    dest.prepare_staging_table(STAGING, "users", schema, pk)
    dest.write_staging(STAGING, iter(records))
    return dest


def test_destination_registered_name():
    assert PostgresDestination.name == "postgres"


def test_prepare_creates_staging_and_final(pg_config):
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    finally:
        dest.close()

    staging_cols = _cols(pg_config, STAGING)
    assert {"id", "name", "_dr_extracted_at", "_dr_operation", "_dr_seq"} <= staging_cols
    final_cols = _cols(pg_config, "users")
    assert {"id", "name"} <= final_cols
    assert "_dr_record_key" not in final_cols  # no metadata pollution in the final table


def test_append_writes_all(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice", "k1", "h1"), _rec(2, "Bob", "k2", "h2")])
    try:
        result = dest.merge_to_final(STAGING, "users", PK, WriteMode.APPEND, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert result.records_written == 2
    assert _rows(pg_config, "SELECT count(*) FROM users")[0][0] == 2


def test_append_dedups_on_pk(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice", "k1", "h1")])
    dest.merge_to_final(STAGING, "users", PK, WriteMode.APPEND, DeleteStrategy.IGNORE)
    # Reprocess the same event (id 1) plus a new one — id 1 must not duplicate.
    dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    dest.write_staging(STAGING, iter([_rec(1, "Alice", "k1", "h1"), _rec(2, "Bob", "k2", "h2")]))
    try:
        result = dest.merge_to_final(STAGING, "users", PK, WriteMode.APPEND, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert result.records_written == 1  # only id 2 inserted
    assert {r[0] for r in _rows(pg_config, "SELECT id FROM users")} == {1, 2}
    assert _rows(pg_config, "SELECT count(*) FROM users")[0][0] == 2


def test_replace_overwrites(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice", "k1", "h1")])
    dest.merge_to_final(STAGING, "users", PK, WriteMode.REPLACE, DeleteStrategy.IGNORE)
    dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    dest.write_staging(STAGING, iter([_rec(2, "Bob", "k2", "h2")]))
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.REPLACE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert {r[0] for r in _rows(pg_config, "SELECT name FROM users")} == {"Bob"}


def test_merge_upserts_on_pk(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice", "k1", "h1"), _rec(2, "Bob", "k2", "h2")])
    r1 = dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    assert r1.records_written == 2

    dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    dest.write_staging(
        STAGING,
        iter(
            [
                _rec(1, "Alicia", "k1", "h1b"),
                _rec(3, "Cara", "k3", "h3"),
            ]
        ),
    )
    try:
        r2 = dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert r2.records_written == 2  # id 1 updated + id 3 inserted
    by_id = dict(_rows(pg_config, "SELECT id, name FROM users"))
    assert by_id == {1: "Alicia", 2: "Bob", 3: "Cara"}


def test_merge_dedups_in_batch_most_recent_wins(pg_config):
    # Two rows with the same PK in one batch would previously error
    # ("cannot affect row a second time"); now they collapse to the last by _dr_seq.
    dest = _prepared_dest(
        pg_config,
        [
            _rec(1, "First", "k1", "h1"),
            _rec(1, "Second", "k1", "h2"),
        ],
    )
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {1: "Second"}


def test_hard_delete_removes_absent_keys(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice", "k1", "h1"), _rec(2, "Bob", "k2", "h2")])
    dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    dest.write_staging(STAGING, iter([_rec(1, "Alice", "k1", "h1")]))
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.HARD_DELETE)
    finally:
        dest.close()
    assert {r[0] for r in _rows(pg_config, "SELECT id FROM users")} == {1}


def test_staging_has_metadata_final_does_not(pg_config):
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    finally:
        dest.close()
    staging_cols = _cols(pg_config, STAGING)
    final_cols = _cols(pg_config, "users")
    assert {"_dr_operation", "_dr_seq"} <= staging_cols
    assert not any(c.startswith("_dr_") for c in final_cols)


def test_apply_changes_upserts_and_deletes(pg_config):
    dest = _prepared_dest(
        pg_config,
        [
            _rec(1, "Alice", "k1", "h1", Operation.INSERT),
            _rec(2, "Bob", "k2", "h2", Operation.INSERT),
            _rec(1, "Alicia", "k1", "h1b", Operation.UPDATE),
            _rec(2, "Bob", "k2", "h2", Operation.DELETE),
        ],
    )
    try:
        dest.apply_changes(STAGING, "users", PK, DeleteStrategy.HARD_DELETE)
    finally:
        dest.close()
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {1: "Alicia"}


def test_apply_changes_collapses_delete_then_insert(pg_config):
    dest = _prepared_dest(
        pg_config,
        [
            _rec(1, "Old", "k1", "h0", Operation.DELETE),
            _rec(1, "New", "k1", "h1", Operation.INSERT),
        ],
    )
    try:
        dest.apply_changes(STAGING, "users", PK, DeleteStrategy.HARD_DELETE)
    finally:
        dest.close()
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {1: "New"}


def test_apply_changes_ignore_skips_deletes(pg_config):
    dest = _prepared_dest(
        pg_config,
        [
            _rec(1, "Alice", "k1", "h1", Operation.INSERT),
            _rec(1, "Alice", "k1", "h1", Operation.DELETE),
        ],
    )
    try:
        dest.apply_changes(STAGING, "users", PK, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {1: "Alice"}


# #192: SOFT_DELETE on a change batch (CDC, CHANGE_TRACKING) -------------------------------


def _soft_changes(pg_config, records, full_snapshot=False):
    dest = _prepared_dest(pg_config, records)
    try:
        return dest.apply_changes(STAGING, "users", PK, DeleteStrategy.SOFT_DELETE, full_snapshot=full_snapshot)
    finally:
        dest.close()


def _marked(pg_config):
    return dict(_rows(pg_config, "SELECT id, _deleted_at IS NOT NULL FROM users"))


def test_apply_changes_soft_delete_marks_a_deleted_key_and_clears_a_returning_one(pg_config):
    _soft_changes(pg_config, [_rec(1, "a", operation=Operation.INSERT), _rec(2, "b", operation=Operation.INSERT)])
    result = _soft_changes(
        pg_config,
        [
            _rec(2, "b", operation=Operation.DELETE),
            # A key the table never had: left alone, never a row of only its key.
            _rec(3, None, operation=Operation.DELETE),
            _rec(1, "a2", operation=Operation.UPDATE),
        ],
    )
    assert _marked(pg_config) == {1: False, 2: True}
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {1: "a2", 2: "b"}
    assert (result.records_updated, result.records_deleted) == (1, 1)

    _soft_changes(pg_config, [_rec(2, "b2", operation=Operation.INSERT)])
    assert _marked(pg_config) == {1: False, 2: False}
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {1: "a2", 2: "b2"}


def test_apply_changes_soft_delete_keeps_when_a_row_was_first_deleted(pg_config):
    _soft_changes(pg_config, [_rec(1, "a", operation=Operation.INSERT)])
    _soft_changes(pg_config, [_rec(1, "a", operation=Operation.DELETE)])
    (first,) = _rows(pg_config, "SELECT _deleted_at FROM users")[0]
    result = _soft_changes(pg_config, [_rec(1, "a", operation=Operation.DELETE)])
    assert _rows(pg_config, "SELECT _deleted_at FROM users") == [(first,)]
    assert result.records_deleted == 0


def test_apply_changes_soft_delete_takes_a_keys_last_change(pg_config):
    _soft_changes(pg_config, [_rec(1, "a", operation=Operation.INSERT), _rec(2, "b", operation=Operation.INSERT)])
    _soft_changes(
        pg_config,
        [
            _rec(1, "a", operation=Operation.DELETE),
            _rec(1, "a2", operation=Operation.INSERT),
            _rec(2, "b2", operation=Operation.UPDATE),
            _rec(2, "b2", operation=Operation.DELETE),
        ],
    )
    assert _marked(pg_config) == {1: False, 2: True}
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {1: "a2", 2: "b"}


def test_apply_changes_soft_delete_full_snapshot_marks_keys_absent_from_it(pg_config):
    _soft_changes(pg_config, [_rec(1, "a", operation=Operation.INSERT), _rec(2, "b", operation=Operation.INSERT)])
    result = _soft_changes(pg_config, [_rec(2, "b", operation=Operation.INSERT)], full_snapshot=True)
    assert _marked(pg_config) == {1: True, 2: False}
    assert result.records_deleted == 1


def test_apply_changes_soft_delete_truncate_marks_every_live_row(pg_config):
    _apply_wide(
        pg_config,
        [_event(Operation.INSERT, id=1, name="a", flag=0), _event(Operation.INSERT, id=2, name="b", flag=0)],
        DeleteStrategy.SOFT_DELETE,
    )
    result = _apply_wide(
        pg_config,
        [
            _event(Operation.TRUNCATE),
            _event(Operation.INSERT, id=2, name="b2", flag=1),
            _event(Operation.INSERT, id=3, name="c", flag=0),
        ],
        DeleteStrategy.SOFT_DELETE,
    )
    assert _wide_rows(pg_config) == [(1, "a", 0), (2, "b2", 1), (3, "c", 0)]
    # Key 2, brought back after the truncate, is updated and never counted as deleted, as on Delta.
    assert (result.records_inserted, result.records_updated, result.records_deleted) == (1, 1, 1)
    assert _marked(pg_config) == {1: True, 2: False, 3: False}


def test_writes_to_existing_table(pg_config):
    # A pre-existing table with no _dr_ columns and its own PK.
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, name text)", "INSERT INTO users VALUES (1, 'Old')")
    dest = _prepared_dest(pg_config, [_rec(1, "New", "k1", "h1"), _rec(2, "Bob", "k2", "h2")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {1: "New", 2: "Bob"}
    assert not any(c.startswith("_dr_") for c in _cols(pg_config, "users"))


def test_schema_evolution_adds_column(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, name text)")
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": "text", "email": "text"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", schema, PK)
    finally:
        dest.close()
    assert "email" in _cols(pg_config, "users")


def test_schema_evolution_widens_type(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, name varchar(10))")
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": "character varying(50)"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", schema, PK)
    finally:
        dest.close()
    assert _col_type(pg_config, "users", "name") == "character varying(50)"


def test_schema_evolution_existing_wider_is_noop(pg_config):
    # Destination column is already wider than the source: must not error or change it.
    _exec(pg_config, "CREATE TABLE users (id bigint PRIMARY KEY, name text)")
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": "text"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", schema, PK)  # must not raise
    finally:
        dest.close()
    assert _col_type(pg_config, "users", "id") == "bigint"


def test_schema_evolution_adds_pk_column_then_indexes(pg_config):
    # Existing table lacks the PK column entirely; reconcile must add it before
    # creating the unique index it references.
    _exec(pg_config, "CREATE TABLE users (name text)")
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": "text"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", schema, PK)  # must not raise
    finally:
        dest.close()
    assert "id" in _cols(pg_config, "users")


def test_schema_evolution_incompatible_raises(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, val text)")
    schema = SourceSchema(stream="users", columns={"id": "integer", "val": "integer"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        with pytest.raises(PipelineConfigError, match="Incompatible type change"):
            dest.prepare_staging_table(STAGING, "users", schema, PK)
    finally:
        dest.close()


def test_schema_evolution_refuses_a_bigint_source_into_a_narrow_numeric(pg_config):
    # bigint into numeric(10,2) was treated as "destination already wider" and left alone,
    # so any value past 99,999,999 failed the insert with numeric overflow on every retry.
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, val numeric(10,2))")
    schema = SourceSchema(stream="users", columns={"id": "integer", "val": "bigint"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        with pytest.raises(PipelineConfigError, match="Incompatible type change"):
            dest.prepare_staging_table(STAGING, "users", schema, PK)
    finally:
        dest.close()


def test_schema_evolution_does_not_pad_existing_values_into_char(pg_config):
    # ALTER ... TYPE character(20) rewrote every 'ab' as 'ab' plus 18 spaces.
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, val varchar(10))")
    _exec(pg_config, "INSERT INTO users VALUES (1, 'ab')")
    schema = SourceSchema(stream="users", columns={"id": "integer", "val": "character(20)"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        with pytest.raises(PipelineConfigError, match="Incompatible type change"):
            dest.prepare_staging_table(STAGING, "users", schema, PK)
    finally:
        dest.close()
    assert _col_type(pg_config, "users", "val") == "character varying(10)"
    assert _rows(pg_config, "SELECT val FROM users") == [("ab",)]


def test_schema_evolution_keeps_dropped_column(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, name text, legacy text)")
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    finally:
        dest.close()
    assert "legacy" in _cols(pg_config, "users")


def test_composite_pk_merge(pg_config):
    schema = SourceSchema(stream="events", columns={"a": "integer", "b": "integer", "v": "text"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    dest.prepare_staging_table(STAGING, "events", schema, ["a", "b"])
    dest.write_staging(
        STAGING,
        iter(
            [
                Record(stream="events", data={"a": 1, "b": 1, "v": "x"}, extracted_at=datetime.now(timezone.utc)),
            ]
        ),
    )
    dest.merge_to_final(STAGING, "events", ["a", "b"], WriteMode.MERGE, DeleteStrategy.IGNORE)
    # Re-upsert the same composite key with a new value.
    dest.prepare_staging_table(STAGING, "events", schema, ["a", "b"])
    dest.write_staging(
        STAGING,
        iter(
            [
                Record(stream="events", data={"a": 1, "b": 1, "v": "y"}, extracted_at=datetime.now(timezone.utc)),
            ]
        ),
    )
    try:
        dest.merge_to_final(STAGING, "events", ["a", "b"], WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert _rows(pg_config, "SELECT a, b, v FROM events") == [(1, 1, "y")]


def test_custom_type_falls_back_to_text(pg_config):
    schema = SourceSchema(stream="users", columns={"id": "integer", "status": "some_enum_type"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", schema, PK)
    finally:
        dest.close()
    assert _col_type(pg_config, "users", "status") == "text"


def test_cleanup_stale_staging_tables(pg_config):
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table("_dr_staging_aaaa", "users", SCHEMA, PK)
        dest.prepare_staging_table("_dr_staging_bbbb", "users", SCHEMA, PK)
        dropped = dest.cleanup_stale_staging_tables(["aa-aa"])
    finally:
        dest.close()
    assert dropped == 1
    remaining = {
        r[0]
        for r in _rows(
            pg_config,
            "SELECT table_name FROM information_schema.tables WHERE table_name LIKE '\\_dr\\_staging%'",
        )
    }
    assert remaining == {"_dr_staging_aaaa"}


TYPED_SCHEMA = SourceSchema(
    stream="typed",
    columns={
        "id": "integer",
        "blob": "bytea",
        "doc": "jsonb",
        "tags": "text[]",
        "nums": "integer[]",
    },
)


def _typed_rec(rid, blob, doc, tags, nums):
    return Record(
        stream="typed",
        data={"id": rid, "blob": blob, "doc": doc, "tags": tags, "nums": nums},
        extracted_at=datetime.now(timezone.utc),
    )


def test_copy_roundtrip_exotic_types(pg_config):
    row1 = _typed_rec(
        1,
        b"\x00\xffhi",
        {"k": [1, 2, {"n": None}]},
        ["a,b", 'x"y', "p\\q", None],
        [1, 2, 3],
    )
    row2 = _typed_rec(2, None, None, None, None)
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "typed", TYPED_SCHEMA, ["id"])
        dest.write_staging(STAGING, iter([row1, row2]))
    finally:
        dest.close()

    rows = _rows(
        pg_config,
        f"SELECT id, blob, doc, tags, nums FROM {STAGING} ORDER BY id",
    )
    rid, blob, doc, tags, nums = rows[0]
    assert rid == 1
    assert bytes(blob) == b"\x00\xffhi"
    assert doc == {"k": [1, 2, {"n": None}]}
    assert tags == ["a,b", 'x"y', "p\\q", None]
    assert nums == [1, 2, 3]
    assert rows[1] == (2, None, None, None, None)


def test_copy_roundtrip_merges_to_final(pg_config):
    row = _typed_rec(1, b"hi", {"a": 1}, ["x", "y"], [9])
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "typed", TYPED_SCHEMA, ["id"])
        dest.write_staging(STAGING, iter([row]))
        dest.merge_to_final(STAGING, "typed", ["id"], WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()

    rows = _rows(pg_config, "SELECT id, blob, doc, tags, nums FROM typed")
    rid, blob, doc, tags, nums = rows[0]
    assert (rid, bytes(blob), doc, tags, nums) == (1, b"hi", {"a": 1}, ["x", "y"], [9])


def test_copy_distinguishes_empty_string_from_null(pg_config):
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": "text"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", schema, PK)
        dest.write_staging(
            STAGING,
            iter(
                [
                    Record(stream="users", data={"id": 1, "name": ""}, extracted_at=datetime.now(timezone.utc)),
                    Record(stream="users", data={"id": 2, "name": None}, extracted_at=datetime.now(timezone.utc)),
                ]
            ),
        )
    finally:
        dest.close()
    rows = _rows(pg_config, f"SELECT id, name FROM {STAGING} ORDER BY id")
    assert rows == [(1, ""), (2, None)]


def _not_null(config, table, col):
    return _rows(
        config,
        "SELECT a.attnotnull FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
        f"WHERE c.relname = '{table}' AND a.attname = '{col}'",
    )[0][0]


def test_create_mirrors_not_null(pg_config):
    schema = SourceSchema(
        stream="users",
        columns={"id": "integer", "name": "text", "bio": "text"},
        not_null={"id", "name"},
    )
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", schema, ["id"])
    finally:
        dest.close()
    assert _not_null(pg_config, "users", "name") is True
    assert _not_null(pg_config, "users", "bio") is False


def test_staging_is_nullable_even_when_source_not_null(pg_config):
    # staging must allow NULL (CDC DELETE rows stage PK-only, other columns NULL)
    schema = SourceSchema(
        stream="users",
        columns={"id": "integer", "name": "text"},
        not_null={"id", "name"},
    )
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", schema, ["id"])
    finally:
        dest.close()
    assert _not_null(pg_config, STAGING, "name") is False


def test_added_column_is_nullable_despite_source_not_null(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, name text)")
    _exec(pg_config, "INSERT INTO users VALUES (1, 'a')")  # populated
    schema = SourceSchema(
        stream="users",
        columns={"id": "integer", "name": "text", "email": "text"},
        not_null={"id", "name", "email"},
    )
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", schema, ["id"])  # must not raise
    finally:
        dest.close()
    assert _not_null(pg_config, "users", "email") is False


def test_tighten_not_null_when_final_clean(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, name text)")  # name nullable
    _exec(pg_config, "INSERT INTO users VALUES (1, 'a')")  # no NULLs in name
    schema = SourceSchema(
        stream="users",
        columns={"id": "integer", "name": "text"},
        not_null={"id", "name"},
    )
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", schema, ["id"])
    finally:
        dest.close()
    assert _not_null(pg_config, "users", "name") is True


def test_a_not_null_column_with_empty_rows_waits_for_them_to_be_filled(pg_config):
    # Rows not read since it was empty (a column copied again, #210): every run ended CONFIG_ERROR
    # here, before the read that would fill them.
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, name text)")
    _exec(pg_config, "INSERT INTO users VALUES (1, NULL)")
    schema = SourceSchema(
        stream="users",
        columns={"id": "integer", "name": "text"},
        not_null={"id", "name"},
    )
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", schema, ["id"])
        assert _not_null(pg_config, "users", "name") is False
        _exec(pg_config, "UPDATE users SET name = 'a'")
        dest.prepare_staging_table(STAGING, "users", schema, ["id"])
    finally:
        dest.close()
    assert _not_null(pg_config, "users", "name") is True


def test_loosen_not_null_when_source_nullable(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, name text NOT NULL)")
    schema = SourceSchema(
        stream="users",
        columns={"id": "integer", "name": "text"},
        not_null={"id"},  # name loosened
    )
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", schema, ["id"])
    finally:
        dest.close()
    assert _not_null(pg_config, "users", "name") is False


def _ts_rec(rid, name, ts, operation=None):
    return Record(stream="users", data={"id": rid, "name": name}, extracted_at=ts, operation=operation)


def test_final_has_curated_extracted_at_column(pg_config):
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    finally:
        dest.close()
    assert _col_type(pg_config, "users", "_extracted_at") == "timestamp with time zone"


def test_merge_populates_extracted_at(pg_config):
    ts = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        dest.write_staging(STAGING, iter([_ts_rec(1, "Alice", ts)]))
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert _rows(pg_config, "SELECT _extracted_at FROM users WHERE id = 1")[0][0] == ts


def test_merge_refreshes_extracted_at_on_upsert(pg_config):
    ts1 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    ts2 = datetime(2026, 2, 2, tzinfo=timezone.utc)
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        dest.write_staging(STAGING, iter([_ts_rec(1, "Alice", ts1)]))
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        dest.write_staging(STAGING, iter([_ts_rec(1, "Alicia", ts2)]))
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert _rows(pg_config, "SELECT _extracted_at FROM users WHERE id = 1")[0][0] == ts2


def test_append_keeps_first_extracted_at(pg_config):
    ts1 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    ts2 = datetime(2026, 2, 2, tzinfo=timezone.utc)
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        dest.write_staging(STAGING, iter([_ts_rec(1, "Alice", ts1)]))
        dest.merge_to_final(STAGING, "users", PK, WriteMode.APPEND, DeleteStrategy.IGNORE)
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        dest.write_staging(STAGING, iter([_ts_rec(1, "Alicia", ts2)]))
        dest.merge_to_final(STAGING, "users", PK, WriteMode.APPEND, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert _rows(pg_config, "SELECT _extracted_at FROM users WHERE id = 1")[0][0] == ts1


def test_preexisting_table_gets_extracted_at_column(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, name text)")
    _exec(pg_config, "INSERT INTO users VALUES (1, 'a')")
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    finally:
        dest.close()
    assert _col_type(pg_config, "users", "_extracted_at") == "timestamp with time zone"


def test_source_column_named_extracted_at_raises(pg_config):
    schema = SourceSchema(stream="users", columns={"id": "integer", "_extracted_at": "timestamp with time zone"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        with pytest.raises(PipelineConfigError, match="_extracted_at"):
            dest.prepare_staging_table(STAGING, "users", schema, PK)
    finally:
        dest.close()


def test_cdc_apply_populates_extracted_at(pg_config):
    ts = datetime(2026, 3, 3, tzinfo=timezone.utc)
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        dest.write_staging(STAGING, iter([_ts_rec(1, "Alice", ts, Operation.INSERT)]))
        dest.apply_changes(STAGING, "users", PK, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert _rows(pg_config, "SELECT _extracted_at FROM users WHERE id = 1")[0][0] == ts


def test_fresh_create_extracted_at_not_null_with_default(pg_config):
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    finally:
        dest.close()
    assert _not_null(pg_config, "users", "_extracted_at") is True
    default = _rows(
        pg_config,
        "SELECT column_default FROM information_schema.columns "
        "WHERE table_name = 'users' AND column_name = '_extracted_at'",
    )[0][0]
    assert default is not None and "now()" in default


def test_preexisting_extracted_at_stays_nullable(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, name text)")
    _exec(pg_config, "INSERT INTO users VALUES (1, 'a')")
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    finally:
        dest.close()
    assert _not_null(pg_config, "users", "_extracted_at") is False


def test_copy_roundtrip_bytea_array(pg_config):
    schema = SourceSchema(stream="b", columns={"id": "integer", "blobs": "bytea[]"})
    rec = Record(
        stream="b",
        data={"id": 1, "blobs": [b"hi", b"\x00\xff", None]},
        extracted_at=datetime.now(timezone.utc),
    )
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "b", schema, ["id"])
        dest.write_staging(STAGING, iter([rec]))
    finally:
        dest.close()
    blobs = _rows(pg_config, f"SELECT blobs FROM {STAGING} WHERE id = 1")[0][0]
    assert [bytes(b) if b is not None else None for b in blobs] == [b"hi", b"\x00\xff", None]


def test_copy_streams_large_batch(pg_config):
    n = 5000
    recs = [_rec(i, f"name{i}") for i in range(n)]
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        dest.write_staging(STAGING, iter(recs))
    finally:
        dest.close()
    assert _rows(pg_config, f"SELECT count(*) FROM {STAGING}")[0][0] == n
    assert _rows(pg_config, f"SELECT name FROM {STAGING} WHERE id = 4999")[0][0] == "name4999"


def test_drop_final_table_removes_it(pg_config):
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        assert _rows(pg_config, "SELECT to_regclass('public.users')")[0][0] is not None
        dest.drop_final_table("users")
        assert _rows(pg_config, "SELECT to_regclass('public.users')")[0][0] is None
    finally:
        dest.close()


def test_drop_final_table_is_idempotent(pg_config):
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.drop_final_table("never_existed")
        dest.drop_final_table("never_existed")
    finally:
        dest.close()


def test_drop_staging_table_removes_it(pg_config):
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        assert _rows(pg_config, f"SELECT to_regclass('public.{STAGING}')")[0][0] is not None
        dest.drop_staging_table(STAGING)
        assert _rows(pg_config, f"SELECT to_regclass('public.{STAGING}')")[0][0] is None
    finally:
        dest.close()


def test_drop_staging_table_gives_up_on_a_lock_instead_of_hanging(pg_config):
    import time

    from psycopg2 import errors

    dest = PostgresDestination()
    dest.connect(pg_config)
    reader = psycopg2.connect(**pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        with reader.cursor() as cur:
            cur.execute(f"SELECT count(*) FROM public.{STAGING}")  # holds ACCESS SHARE
        started = time.monotonic()
        with pytest.raises(errors.LockNotAvailable):
            dest.drop_staging_table(STAGING)
        assert time.monotonic() - started < 15
        reader.rollback()
        dest.drop_staging_table(STAGING)
        assert _rows(pg_config, f"SELECT to_regclass('public.{STAGING}')")[0][0] is None
    finally:
        reader.close()
        dest.close()


def test_drop_final_table_quotes_awkward_names(pg_config):
    _exec(pg_config, 'CREATE TABLE "weird name" (id integer)')
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.drop_final_table("weird name")
    finally:
        dest.close()
    assert _rows(pg_config, """SELECT to_regclass('public."weird name"')""")[0][0] is None


def test_drop_final_table_only_touches_the_destination_schema(pg_config):
    # H-10: a qualified stream used to address any schema in the destination database.
    _exec(pg_config, "CREATE SCHEMA IF NOT EXISTS other", "CREATE TABLE other.things (id integer)")
    dest = PostgresDestination()
    dest.connect(pg_config)  # schema defaults to public
    try:
        dest.drop_final_table("other.things")
    finally:
        dest.close()
    assert _rows(pg_config, "SELECT to_regclass('other.things')")[0][0] == "other.things"

    dest = PostgresDestination()
    dest.connect({**pg_config, "schema": "other"})
    try:
        dest.drop_final_table("things")
    finally:
        dest.close()
    assert _rows(pg_config, "SELECT to_regclass('other.things')")[0][0] is None


def test_final_table_gets_deleted_at_column(pg_config):
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    finally:
        dest.close()
    assert "_deleted_at" in _cols(pg_config, "users")
    assert _col_type(pg_config, "users", "_deleted_at") == "timestamp with time zone"


def test_deleted_at_is_nullable_so_null_means_live(pg_config):
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    finally:
        dest.close()
    notnull = _rows(
        pg_config,
        "SELECT a.attnotnull FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
        "WHERE c.relname = 'users' AND a.attname = '_deleted_at'",
    )[0][0]
    assert notnull is False


def test_deleted_at_added_to_pre_existing_table(pg_config):
    _exec(pg_config, "CREATE TABLE users (id integer PRIMARY KEY, name text)")
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    finally:
        dest.close()
    assert "_deleted_at" in _cols(pg_config, "users")


def test_source_column_named_deleted_at_is_rejected(pg_config):
    schema = SourceSchema(stream="users", columns={"id": "integer", "_deleted_at": "text"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        with pytest.raises(PipelineConfigError, match="_deleted_at"):
            dest.prepare_staging_table(STAGING, "users", schema, PK)
    finally:
        dest.close()


@pytest.mark.parametrize("name", ["_dr_note", "_dr_seq", "_dr_operation", "_dr_absent", "_dr_extracted_at"])
def test_source_column_with_the_dr_prefix_is_rejected(pg_config, name):
    # `_dr_` marks Ferryman's staging machinery, and a column is "data" only if it does not
    # start with it. `_dr_note` was created but never populated or merged (silently lost);
    # `_dr_seq` and the others failed staging creation with a duplicate-column error.
    schema = SourceSchema(stream="users", columns={"id": "integer", name: "text"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        with pytest.raises(PipelineConfigError, match=name):
            dest.prepare_staging_table(STAGING, "users", schema, PK)
    finally:
        dest.close()


@pytest.mark.parametrize("name", ["dr_note", "a_dr_b", "_dr", "_drx"])
def test_source_column_that_only_resembles_the_dr_prefix_is_fine(pg_config, name):
    schema = SourceSchema(stream="users", columns={"id": "integer", name: "text"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", schema, PK)
    finally:
        dest.close()
    assert name in _cols(pg_config, "users")


def test_staging_table_has_no_deleted_at(pg_config):
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    finally:
        dest.close()
    assert "_deleted_at" not in _cols(pg_config, STAGING)


def _soft(dest, records):
    dest.write_staging(STAGING, iter(records))
    return dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.SOFT_DELETE)


def _deleted_map(pg_config):
    return dict(_rows(pg_config, "SELECT id, _deleted_at FROM users ORDER BY id"))


def test_soft_delete_marks_rows_absent_from_staging(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "a"), _rec(2, "b")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.SOFT_DELETE)
        _exec(pg_config, f"TRUNCATE {STAGING}")
        _soft(dest, [_rec(1, "a")])
    finally:
        dest.close()

    marks = _deleted_map(pg_config)
    assert marks[1] is None
    assert marks[2] is not None


def test_soft_delete_keeps_the_row(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "a"), _rec(2, "b")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.SOFT_DELETE)
        _exec(pg_config, f"TRUNCATE {STAGING}")
        _soft(dest, [_rec(1, "a")])
    finally:
        dest.close()
    assert _rows(pg_config, "SELECT count(*) FROM users")[0][0] == 2


def test_soft_delete_is_idempotent(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "a"), _rec(2, "b")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.SOFT_DELETE)
        _exec(pg_config, f"TRUNCATE {STAGING}")
        _soft(dest, [_rec(1, "a")])
        first = _deleted_map(pg_config)[2]
        _exec(pg_config, f"TRUNCATE {STAGING}")
        _soft(dest, [_rec(1, "a")])
        second = _deleted_map(pg_config)[2]
    finally:
        dest.close()
    assert first == second


def test_soft_delete_clears_the_marker_when_a_row_returns(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "a"), _rec(2, "b")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.SOFT_DELETE)
        _exec(pg_config, f"TRUNCATE {STAGING}")
        _soft(dest, [_rec(1, "a")])
        assert _deleted_map(pg_config)[2] is not None
        _exec(pg_config, f"TRUNCATE {STAGING}")
        _soft(dest, [_rec(1, "a"), _rec(2, "b-again")])
    finally:
        dest.close()

    assert _deleted_map(pg_config)[2] is None
    assert _rows(pg_config, "SELECT name FROM users WHERE id = 2")[0][0] == "b-again"


def test_ignore_does_not_touch_existing_markers(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "a"), _rec(2, "b")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.SOFT_DELETE)
        _exec(pg_config, f"TRUNCATE {STAGING}")
        _soft(dest, [_rec(1, "a")])
        marked = _deleted_map(pg_config)[2]
        _exec(pg_config, f"TRUNCATE {STAGING}")
        dest.write_staging(STAGING, iter([_rec(2, "b")]))
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert _deleted_map(pg_config)[2] == marked


def test_hard_delete_still_removes_rows(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "a"), _rec(2, "b")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.HARD_DELETE)
        _exec(pg_config, f"TRUNCATE {STAGING}")
        dest.write_staging(STAGING, iter([_rec(1, "a")]))
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.HARD_DELETE)
    finally:
        dest.close()
    assert [r[0] for r in _rows(pg_config, "SELECT id FROM users")] == [1]


def test_second_run_cannot_touch_staging_held_by_a_live_run(pg_config):
    # C-02: two runs of one pipeline share _dr_staging_<pipeline>. The second run's prepare
    # used to DROP the first run's half-loaded staging table, and the first run then merged a
    # partial set (HARD_DELETE deleted every row missing from it).
    first = PostgresDestination()
    first.connect(pg_config)
    first.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    first.write_staging(STAGING, iter([_rec(1, "a"), _rec(2, "b")]))

    second = PostgresDestination()
    second.connect(pg_config)
    with pytest.raises(RuntimeError, match="another run"):
        second.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    assert _rows(pg_config, f"SELECT count(*) FROM {STAGING}") == [(2,)]

    first.close()
    second.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    second.close()


class _ServerStillTearingDown:
    # A connection whose close() has no effect yet: what the server sees right after a client
    # closes, since a session-level advisory lock is released only when the backend exits,
    # asynchronously. Everything else is the real connection.
    def __init__(self, real):
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)

    def close(self):
        pass


def test_close_releases_the_staging_lock_without_waiting_for_the_server(pg_config):
    # close() relied on the server ending the session to drop the staging lock, so a run that
    # started right after one closed could still find it held (a flaky CI failure of
    # test_second_run_cannot_touch_staging_held_by_a_live_run, and a tiny window in the
    # worker between a hand-back and the next claim).
    first = PostgresDestination()
    first.connect(pg_config)
    first.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    real = first._conn
    first._conn = _ServerStillTearingDown(real)

    first.close()

    second = PostgresDestination()
    second.connect(pg_config)
    try:
        second.prepare_staging_table(STAGING, "users", SCHEMA, PK)  # must not raise
    finally:
        second.close()
        real.close()


def test_close_on_a_broken_connection_does_not_raise(pg_config, mocker):
    # close() runs in the executor's finally block, so the unlock must be best effort.
    log = mocker.patch("ferryman.connectors.destinations.postgres.log")
    dest = PostgresDestination()
    dest.connect(pg_config)
    dest._conn.close()

    dest.close()

    assert dest._conn is None
    log.warning.assert_called_once()


def test_a_run_can_prepare_its_own_staging_again(pg_config):
    dest = PostgresDestination()
    dest.connect(pg_config)
    dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    dest.close()


def _cdc_apply(pg_config, records, delete_strategy, full_snapshot):
    dest = _prepared_dest(pg_config, records)
    try:
        dest.apply_changes(STAGING, "users", PK, delete_strategy, full_snapshot=full_snapshot)
    finally:
        dest.close()


def test_apply_changes_full_snapshot_deletes_keys_absent_from_it(pg_config):
    # A CDC run that re-snapshots (slot lost) must drop rows deleted during the gap: the
    # snapshot only upserts, and no DELETE event exists for them any more.
    _cdc_apply(
        pg_config,
        [_rec(1, "a", operation=Operation.INSERT), _rec(2, "b", operation=Operation.INSERT)],
        DeleteStrategy.HARD_DELETE,
        full_snapshot=False,
    )
    _cdc_apply(pg_config, [_rec(2, "b2", operation=Operation.INSERT)], DeleteStrategy.HARD_DELETE, full_snapshot=True)
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {2: "b2"}


def test_apply_changes_full_snapshot_applies_streamed_deletes_after_it(pg_config):
    _cdc_apply(pg_config, [_rec(1, "a", operation=Operation.INSERT)], DeleteStrategy.HARD_DELETE, full_snapshot=False)
    _cdc_apply(
        pg_config,
        [
            _rec(1, "a", operation=Operation.INSERT),
            _rec(2, "b", operation=Operation.INSERT),
            _rec(1, "a", operation=Operation.DELETE),
        ],
        DeleteStrategy.HARD_DELETE,
        full_snapshot=True,
    )
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {2: "b"}


def test_apply_changes_without_full_snapshot_keeps_absent_keys(pg_config):
    _cdc_apply(pg_config, [_rec(1, "a", operation=Operation.INSERT)], DeleteStrategy.HARD_DELETE, full_snapshot=False)
    _cdc_apply(pg_config, [_rec(2, "b", operation=Operation.INSERT)], DeleteStrategy.HARD_DELETE, full_snapshot=False)
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {1: "a", 2: "b"}


def test_apply_changes_full_snapshot_under_ignore_keeps_absent_keys(pg_config):
    _cdc_apply(pg_config, [_rec(1, "a", operation=Operation.INSERT)], DeleteStrategy.IGNORE, full_snapshot=False)
    _cdc_apply(pg_config, [_rec(2, "b", operation=Operation.INSERT)], DeleteStrategy.IGNORE, full_snapshot=True)
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {1: "a", 2: "b"}


# A change read's re-snapshot that found no rows (a revoked grant, an emptied view) would remove or
# mark every row: refused before anything is touched, as merge_to_final refuses an empty snapshot.
@pytest.mark.parametrize("delete_strategy", [DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE])
@pytest.mark.parametrize("staged", [[], [_rec(1, "a", operation=Operation.DELETE)]])
def test_apply_changes_refuses_an_empty_full_snapshot(pg_config, delete_strategy, staged):
    _cdc_apply(
        pg_config,
        [_rec(1, "a", operation=Operation.INSERT), _rec(2, "b", operation=Operation.INSERT)],
        delete_strategy,
        full_snapshot=False,
    )
    with pytest.raises(RuntimeError, match="refusing to remove the 2 rows in public.users"):
        _cdc_apply(pg_config, staged, delete_strategy, full_snapshot=True)
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {1: "a", 2: "b"}
    assert _rows(pg_config, "SELECT count(*) FROM users WHERE _deleted_at IS NOT NULL") == [(0,)]


def test_apply_changes_takes_an_empty_full_snapshot_with_nothing_to_remove(pg_config):
    # The first run of an empty source, and a soft-deleted table whose every row is marked already.
    _cdc_apply(pg_config, [], DeleteStrategy.HARD_DELETE, full_snapshot=True)
    _cdc_apply(pg_config, [_rec(1, "a", operation=Operation.INSERT)], DeleteStrategy.SOFT_DELETE, full_snapshot=False)
    _cdc_apply(pg_config, [_rec(1, "a", operation=Operation.DELETE)], DeleteStrategy.SOFT_DELETE, full_snapshot=False)
    _cdc_apply(pg_config, [], DeleteStrategy.SOFT_DELETE, full_snapshot=True)
    assert _rows(pg_config, "SELECT id, _deleted_at IS NOT NULL FROM users") == [(1, True)]


_WIDE = SourceSchema(stream="users", columns={"id": "integer", "name": "text", "flag": "integer"})


def _event(op, **data):
    return Record(stream="users", data=data, extracted_at=datetime.now(timezone.utc), operation=op)


def _apply_wide(pg_config, records, delete_strategy=DeleteStrategy.HARD_DELETE):
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", _WIDE, PK)
        dest.write_staging(STAGING, iter(records))
        return dest.apply_changes(STAGING, "users", PK, delete_strategy)
    finally:
        dest.close()


def _wide_rows(pg_config):
    return _rows(pg_config, "SELECT id, name, flag FROM users ORDER BY id")


def test_apply_changes_keeps_a_column_the_event_omitted(pg_config):
    # C-05: wal2json leaves unchanged TOASTed columns out of an UPDATE. They used to stage
    # as NULL and the upsert overwrote the stored value with it.
    _apply_wide(pg_config, [_event(Operation.INSERT, id=1, name="a" * 5000, flag=0)])
    _apply_wide(pg_config, [_event(Operation.UPDATE, id=1, flag=1)])
    assert _wide_rows(pg_config) == [(1, "a" * 5000, 1)]


def test_apply_changes_takes_the_newest_value_sent_within_a_batch(pg_config):
    _apply_wide(pg_config, [_event(Operation.INSERT, id=1, name="old", flag=0)])
    _apply_wide(
        pg_config,
        [
            _event(Operation.UPDATE, id=1, name="new", flag=1),
            _event(Operation.UPDATE, id=1, flag=2),  # name unchanged since the previous event
        ],
    )
    assert _wide_rows(pg_config) == [(1, "new", 2)]


def test_apply_changes_still_writes_an_explicit_null(pg_config):
    _apply_wide(pg_config, [_event(Operation.INSERT, id=1, name="a", flag=0)])
    _apply_wide(pg_config, [_event(Operation.UPDATE, id=1, name=None, flag=1)])
    assert _wide_rows(pg_config) == [(1, None, 1)]


def test_apply_changes_omitted_column_with_ignore_and_deletes(pg_config):
    _apply_wide(pg_config, [_event(Operation.INSERT, id=1, name="a", flag=0)], DeleteStrategy.IGNORE)
    _apply_wide(
        pg_config,
        [
            _event(Operation.UPDATE, id=1, flag=1),
            _event(Operation.DELETE, id=1),
        ],
        DeleteStrategy.IGNORE,
    )
    assert _wide_rows(pg_config) == [(1, "a", 1)]


def test_apply_changes_reinsert_after_delete_uses_the_new_row(pg_config):
    _apply_wide(pg_config, [_event(Operation.INSERT, id=1, name="a", flag=0)])
    _apply_wide(
        pg_config,
        [
            _event(Operation.DELETE, id=1),
            _event(Operation.INSERT, id=1, name="b", flag=5),
            _event(Operation.UPDATE, id=1, flag=6),
        ],
    )
    assert _wide_rows(pg_config) == [(1, "b", 6)]


def test_apply_changes_truncate_clears_the_table_under_hard_delete(pg_config):
    # H-04: a source TRUNCATE was ignored, so every row stayed in the final table forever.
    _apply_wide(
        pg_config, [_event(Operation.INSERT, id=1, name="a", flag=0), _event(Operation.INSERT, id=2, name="b", flag=0)]
    )
    _apply_wide(
        pg_config,
        [
            _event(Operation.INSERT, id=3, name="c", flag=0),
            _event(Operation.TRUNCATE),
            _event(Operation.INSERT, id=4, name="d", flag=0),
            _event(Operation.UPDATE, id=4, flag=1),
        ],
    )
    assert _wide_rows(pg_config) == [(4, "d", 1)]


def test_apply_changes_last_truncate_wins(pg_config):
    _apply_wide(pg_config, [_event(Operation.INSERT, id=1, name="a", flag=0)])
    _apply_wide(
        pg_config,
        [
            _event(Operation.TRUNCATE),
            _event(Operation.INSERT, id=2, name="b", flag=0),
            _event(Operation.TRUNCATE),
        ],
    )
    assert _wide_rows(pg_config) == []


def test_apply_changes_truncate_is_ignored_under_ignore(pg_config):
    _apply_wide(pg_config, [_event(Operation.INSERT, id=1, name="a", flag=0)], DeleteStrategy.IGNORE)
    _apply_wide(
        pg_config,
        [
            _event(Operation.TRUNCATE),
            _event(Operation.INSERT, id=2, name="b", flag=0),
        ],
        DeleteStrategy.IGNORE,
    )
    assert _wide_rows(pg_config) == [(1, "a", 0), (2, "b", 0)]


@pytest.mark.parametrize(
    "existing_index",
    [
        "CREATE UNIQUE INDEX users_partial ON users (id) WHERE id > 100",
        "CREATE UNIQUE INDEX users_expr ON users (id, (lower(name)))",
    ],
)
def test_merge_into_a_table_whose_only_unique_index_cant_be_a_conflict_target(pg_config, existing_index):
    # M-08: a partial or expression unique index was taken as covering the PK, no usable
    # index was created, and ON CONFLICT (id) failed every run ("no unique or exclusion
    # constraint matching the ON CONFLICT specification").
    _exec(pg_config, "CREATE TABLE users (id integer NOT NULL, name text)", existing_index)
    dest = _prepared_dest(pg_config, [_rec(1, "a"), _rec(2, "b")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {1: "a", 2: "b"}


def _prepare(pg_config, table, pk, columns=None):
    schema = SourceSchema(stream=table, columns=columns or {"id": "integer", "region": "text", "name": "text"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, table, schema, pk)
        dest._conn.commit()
    finally:
        dest.close()


def _unique_indexes(pg_config, table):
    return _rows(
        pg_config,
        "SELECT i.relname, pg_get_indexdef(i.oid) FROM pg_index x "
        "JOIN pg_class i ON i.oid = x.indexrelid JOIN pg_class t ON t.oid = x.indrelid "
        f"WHERE t.relname = '{table}' AND x.indisunique ORDER BY 1",
    )


def test_a_changed_primary_key_replaces_the_old_dr_uk_index(pg_config):
    # `<table>_dr_uk` was created on the old key; with the key changed the new CREATE hit
    # "relation already exists" on every retry. The old index would also keep enforcing the
    # old key's uniqueness, rejecting rows the new key allows.
    _exec(pg_config, "CREATE TABLE users (id int, region text, name text)")
    _prepare(pg_config, "users", ["id"])
    assert [n for n, _ in _unique_indexes(pg_config, "users")] == ["users_dr_uk"]

    _prepare(pg_config, "users", ["id", "region"])

    indexes = _unique_indexes(pg_config, "users")
    assert len(indexes) == 1 and "(id, region)" in indexes[0][1]
    _exec(pg_config, "INSERT INTO users VALUES (1, 'eu', 'a'), (1, 'us', 'b')")


def test_a_changed_key_with_duplicates_keeps_the_old_index(pg_config):
    # The old index is dropped in the same transaction as the CREATE, so when the new key has
    # duplicates (a CONFIG_ERROR) nothing is left half-changed.
    _exec(
        pg_config,
        "CREATE TABLE users (id int, region text, name text)",
        "INSERT INTO users VALUES (1, 'eu', 'a'), (2, 'eu', 'b')",
    )
    _prepare(pg_config, "users", ["id"])
    with pytest.raises(PipelineConfigError, match="duplicate primary keys"):
        _prepare(pg_config, "users", ["region"])
    assert [n for n, _ in _unique_indexes(pg_config, "users")] == ["users_dr_uk"]
    assert "(id)" in _unique_indexes(pg_config, "users")[0][1]


def test_a_63_character_table_name_does_not_collide_with_its_own_index(pg_config):
    # `<table>_dr_uk` is cut to 63 bytes, which for a 63-character table is the table's name.
    table = "t" * 63
    _exec(pg_config, f'CREATE TABLE "{table}" (id int, region text, name text)')
    _prepare(pg_config, table, ["id"])
    assert len(_unique_indexes(pg_config, table)) == 1


def test_another_relation_holding_the_index_name_is_a_config_error(pg_config):
    # Not an index Ferryman made on this table: refuse clearly instead of failing forever.
    _exec(pg_config, "CREATE TABLE users (id int, region text, name text)", "CREATE TABLE users_dr_uk (x int)")
    with pytest.raises(PipelineConfigError, match="users_dr_uk"):
        _prepare(pg_config, "users", ["id"])


def test_a_unique_index_with_include_columns_is_reused(pg_config):
    _exec(
        pg_config,
        "CREATE TABLE users (id integer NOT NULL, name text)",
        "CREATE UNIQUE INDEX users_cov ON users (id) INCLUDE (name)",
    )
    dest = _prepared_dest(pg_config, [_rec(1, "a")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    indexes = _rows(pg_config, "SELECT indexname FROM pg_indexes WHERE tablename = 'users'")
    assert sorted(i for (i,) in indexes) == ["users_cov"], "no redundant _dr_uk index"


def test_a_not_null_column_the_source_dropped_is_relaxed(pg_config):
    # M-13: columns are never dropped from the final table, but its NOT NULL stayed, so
    # once the source stopped sending the column every insert failed, retried forever.
    _exec(pg_config, "CREATE TABLE users (id integer PRIMARY KEY, name text, legacy text NOT NULL)")
    dest = _prepared_dest(pg_config, [_rec(1, "a")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert _rows(pg_config, "SELECT id, name, legacy FROM users") == [(1, "a", None)]
    assert (
        _rows(
            pg_config,
            "SELECT attnotnull FROM pg_attribute WHERE attrelid = 'users'::regclass AND attname = '_extracted_at'",
        )[0][0]
        is False
    ), "curated column untouched"


def test_timestamp_precision_is_widened_in_place(pg_config):
    _exec(pg_config, "CREATE TABLE users (id integer PRIMARY KEY, ts timestamp(0) without time zone)")
    schema = SourceSchema(stream="users", columns={"id": "integer", "ts": "timestamp without time zone"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", schema, PK)
    finally:
        dest.close()
    assert _col_type(pg_config, "users", "ts") == "timestamp without time zone"


def _merge_empty(pg_config, write_mode, delete_strategy):
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        dest.merge_to_final(STAGING, "users", PK, write_mode, delete_strategy)
    finally:
        dest.close()


@pytest.mark.parametrize(
    "write_mode, delete_strategy",
    [
        (WriteMode.MERGE, DeleteStrategy.HARD_DELETE),
        (WriteMode.MERGE, DeleteStrategy.SOFT_DELETE),
        (WriteMode.REPLACE, DeleteStrategy.IGNORE),
    ],
)
def test_an_empty_snapshot_never_empties_a_populated_table(pg_config, write_mode, delete_strategy):
    # M-20: a source that came back empty (a revoked grant, an RLS policy, a transiently
    # empty view) deleted, soft-deleted or truncated every destination row and SUCCEEDED.
    dest = _prepared_dest(pg_config, [_rec(1, "a"), _rec(2, "b")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    with pytest.raises(RuntimeError, match="no rows"):
        _merge_empty(pg_config, write_mode, delete_strategy)
    assert _rows(pg_config, "SELECT id, _deleted_at FROM users ORDER BY id") == [(1, None), (2, None)]


def test_an_empty_snapshot_into_an_empty_table_is_fine(pg_config):
    _merge_empty(pg_config, WriteMode.MERGE, DeleteStrategy.HARD_DELETE)
    _merge_empty(pg_config, WriteMode.REPLACE, DeleteStrategy.IGNORE)


def test_an_empty_snapshot_without_delete_handling_is_fine(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "a")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    _merge_empty(pg_config, WriteMode.MERGE, DeleteStrategy.IGNORE)
    assert _rows(pg_config, "SELECT id FROM users") == [(1,)]


def test_cleanup_skips_a_staging_table_a_live_run_holds(pg_config):
    # M-27: active pipeline ids were read before the staging tables were listed, so a run
    # claimed in between had its fresh staging table dropped mid-load. The staging lock is
    # the precise "in use" signal.
    live = "_dr_staging_" + "a" * 32
    stale = "_dr_staging_" + "b" * 32
    running = PostgresDestination()
    running.connect(pg_config)
    running.prepare_staging_table(live, "users", SCHEMA, PK)
    _exec(pg_config, f"CREATE TABLE {stale} (id integer)")

    janitor = PostgresDestination()
    janitor.connect(pg_config)
    try:
        dropped = janitor.cleanup_stale_staging_tables(active_pipeline_ids=[])
    finally:
        janitor.close()
        running.close()
    tables = {t for (t,) in _rows(pg_config, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
    assert live in tables, "a staging table held by a live run must survive"
    assert stale not in tables
    assert dropped == 1


def test_a_failed_cleanup_leaves_the_connection_usable(pg_config):
    # The run swallows a cleanup failure and carries on with the same connection, so the
    # cleanup must not leave it inside an aborted transaction.
    _exec(
        pg_config,
        "CREATE TABLE base (id integer)",
        "CREATE VIEW _dr_staging_cccccccccccccccccccccccccccccccc AS SELECT * FROM base",
    )
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        with pytest.raises(psycopg2.errors.WrongObjectType):  # the real error, not a mask
            dest.cleanup_stale_staging_tables(active_pipeline_ids=[])
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    finally:
        dest.close()


def _as_control_plane(monkeypatch, pg_config, allow):
    monkeypatch.setenv(
        "FERRYMAN_DB_URL",
        f"postgresql://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}",
    )
    if allow:
        monkeypatch.setenv("FERRYMAN_ALLOW_CONTROL_PLANE_DESTINATION", "true")
    # Ferryman's own tables live wherever alembic_version is.
    _exec(pg_config, "CREATE TABLE public.alembic_version (version_num varchar(32))", "CREATE SCHEMA dst")


def test_a_destination_on_the_control_plane_is_refused_unless_allowed(pg_config, monkeypatch):
    _as_control_plane(monkeypatch, pg_config, allow=False)
    with pytest.raises(PipelineConfigError, match="FERRYMAN_ALLOW_CONTROL_PLANE_DESTINATION"):
        PostgresDestination().connect({**pg_config, "schema": "dst"})


def test_an_allowed_control_plane_destination_writes_outside_ferrymans_schema(pg_config, monkeypatch):
    _as_control_plane(monkeypatch, pg_config, allow=True)
    dest = PostgresDestination()
    dest.connect({**pg_config, "schema": "dst"})
    try:
        schema = SourceSchema(stream="users", columns={"id": "integer", "name": "text"})
        dest.prepare_staging_table("_dr_staging_x", "users", schema, ["id"])
        dest.write_staging("_dr_staging_x", iter([_rec(1, "a")]))
        dest.merge_to_final("_dr_staging_x", "users", ["id"], WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert _rows(pg_config, "SELECT id, name FROM dst.users") == [(1, "a")]


def test_an_allowed_control_plane_destination_never_targets_ferrymans_own_schema(pg_config, monkeypatch):
    # With schema public and stream "users", a REPLACE pipeline would truncate Ferryman's
    # own users table; MERGE would overwrite secrets or pipeline_runs.
    _as_control_plane(monkeypatch, pg_config, allow=True)
    dest = PostgresDestination()
    with pytest.raises(PipelineConfigError, match="Ferryman's own tables"):
        dest.connect({**pg_config, "schema": "public"})
    assert dest._conn is None or dest._conn.closed


def test_namespaces_can_be_listed_and_created_on_the_control_plane_without_a_schema(pg_config, monkeypatch):
    # With no schema configured the default is public, which holds Ferryman's tables, so
    # connect() refuses it. Choosing another schema is exactly what a user does next, and
    # listing or creating one cannot write into Ferryman's tables.
    _as_control_plane(monkeypatch, pg_config, allow=True)
    with pytest.raises(PipelineConfigError, match="Ferryman's own tables"):
        PostgresDestination().connect(dict(pg_config))

    dest = PostgresDestination()
    dest.connect_for_namespaces(dict(pg_config))
    try:
        dest.create_namespace("warehouse")
        assert {"public", "warehouse", "dst"} <= set(dest.list_namespaces())
    finally:
        dest.close()


def test_namespace_access_still_obeys_the_control_plane_opt_in(pg_config, monkeypatch):
    _as_control_plane(monkeypatch, pg_config, allow=False)
    with pytest.raises(PipelineConfigError, match="FERRYMAN_ALLOW_CONTROL_PLANE_DESTINATION"):
        PostgresDestination().connect_for_namespaces(dict(pg_config))


def test_a_namespace_only_connection_cannot_be_used_to_write(pg_config, monkeypatch):
    _as_control_plane(monkeypatch, pg_config, allow=True)
    dest = PostgresDestination()
    dest.connect_for_namespaces(dict(pg_config))
    try:
        schema = SourceSchema(stream="users", columns={"id": "integer"})
        with pytest.raises(PipelineConfigError, match="namespace operations only"):
            dest.prepare_staging_table("_dr_staging_x", "users", schema, ["id"])
        with pytest.raises(PipelineConfigError, match="namespace operations only"):
            dest.drop_final_table("users")
    finally:
        dest.close()
    assert _rows(pg_config, "SELECT to_regclass('public.users')") == [(None,)]


def test_the_destination_declares_a_schema_namespace_it_can_create():
    assert PostgresDestination.namespace_key == "schema"
    assert PostgresDestination.namespace_label == "Schema"
    assert PostgresDestination.default_namespace == "public"
    assert PostgresDestination.namespace_creatable is True


def test_the_target_schema_names_a_namespace_and_a_table_that_default_from_the_source():
    props = PostgresDestination.target_schema["properties"]
    assert set(props) == {"namespace", "table"}
    assert props["namespace"]["x-default-from"] == "source.namespace"
    assert props["table"]["x-default-from"] == "source.stream"
    assert PostgresDestination.target_schema["additionalProperties"] is False


def test_the_destination_lists_and_creates_schemas(pg_config):
    dst = PostgresDestination()
    dst.connect(pg_config)
    try:
        assert dst.list_namespaces() == ["public"]
        dst.create_namespace("sales")
        dst.create_namespace("sales")
        assert dst.list_namespaces() == ["public", "sales"]
    finally:
        dst.close()


def test_the_destination_refuses_a_reserved_schema_name(pg_config):
    dst = PostgresDestination()
    dst.connect(pg_config)
    try:
        with pytest.raises(PipelineConfigError):
            dst.create_namespace("pg_catalog")
    finally:
        dst.close()


def _counts(result):
    return (result.records_inserted, result.records_updated, result.records_deleted)


def _restage(dest, records):
    dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    dest.write_staging(STAGING, iter(records))


def test_merge_counts_inserts_apart_from_updates(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice"), _rec(2, "Bob")])
    try:
        first = dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
        _restage(dest, [_rec(1, "Alicia"), _rec(3, "Cara")])
        second = dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert _counts(first) == (2, 0, 0)
    assert _counts(second) == (1, 1, 0)
    assert second.records_written == 2


def _stamps(config, rid=1):
    # The row's physical version and when it was last written: both stay when nothing wrote it.
    return _rows(config, f"SELECT xmin::text, ctid::text, _extracted_at FROM users WHERE id = {rid}")[0]


def test_merge_writes_nothing_for_a_row_read_again_unchanged(pg_config):
    # A run reads at its watermark again (>=), so the last row comes back every time: it was
    # rewritten, and counted updated, whether or not anything in it had changed.
    ts1 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    ts2 = datetime(2026, 2, 2, tzinfo=timezone.utc)
    dest = _prepared_dest(pg_config, [_ts_rec(1, "Alice", ts1), _ts_rec(2, "Bob", ts1)])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
        before = _stamps(pg_config)
        _restage(dest, [_ts_rec(1, "Alice", ts2), _ts_rec(2, "Bobby", ts2), _ts_rec(3, "Cara", ts2)])
        again = dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert _counts(again) == (1, 1, 0)
    assert (again.records_written, again.records_skipped) == (2, 1)
    assert _stamps(pg_config) == before and before[2] == ts1
    assert _rows(pg_config, "SELECT name, _extracted_at FROM users WHERE id = 2") == [("Bobby", ts2)]


@pytest.mark.parametrize(
    "first, second, changed",
    [
        ("Alice", None, True),
        (None, "Alice", True),
        (None, None, False),
        ("Alice", "alice", True),
        ("Alice ", "Alice", True),
    ],
)
def test_merge_tells_a_changed_value_from_the_same_one(pg_config, first, second, changed):
    dest = _prepared_dest(pg_config, [_rec(1, first)])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
        _restage(dest, [_rec(1, second)])
        again = dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert again.records_updated == int(changed)
    assert _rows(pg_config, "SELECT name FROM users") == [(second,)]


_EVERY_TYPE = {
    "id": "integer",
    "n": "numeric(12,4)",
    "f": "double precision",
    "t": "text",
    "v": "character varying(20)",
    "c": "character(4)",
    "b": "boolean",
    "d": "date",
    "ts": "timestamp with time zone",
    "u": "uuid",
    "raw": "bytea",
    "j": "json",
    "jb": "jsonb",
    "a": "integer[]",
    "x": "xml",
    "p": "point",
    "i": "interval",
}
_EVERY_VALUE = {
    "id": 1,
    "n": "12.5000",
    "f": 0.1,
    "t": "héllo",
    "v": "abc",
    "c": "ab",
    "b": True,
    "d": "2026-01-02",
    "ts": "2026-01-02 03:04:05+00",
    "u": "6f1b6b0e-1c1f-4c0e-9f43-0a4b9a8d7c11",
    "raw": "\\x00ff",
    "j": '{"a": 1,  "b": [1, 2]}',
    "jb": '{"b": 2, "a": 1}',
    "a": "{1,2,3}",
    "x": "<a>1</a>",
    "p": "(1,2)",
    "i": "1 mon",
}


def _typed(pg_config, values):
    schema = SourceSchema(stream="users", columns=_EVERY_TYPE)
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", schema, PK)
        dest.write_staging(
            STAGING,
            iter(
                [
                    Record(stream="users", data=values, extracted_at=datetime.now(timezone.utc)),
                ]
            ),
        )
        return dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()


def test_a_row_of_every_kind_of_column_read_again_is_not_rewritten(pg_config):
    # json, xml and point have no equality to compare with (point's is by position, a box's
    # by area): they are compared as text.
    assert _counts(_typed(pg_config, _EVERY_VALUE)) == (1, 0, 0)
    before = _stamps(pg_config)
    assert _counts(_typed(pg_config, _EVERY_VALUE)) == (0, 0, 0)
    assert _stamps(pg_config) == before


@pytest.mark.parametrize(
    "column, value",
    [
        ("n", "12.5001"),
        ("f", 0.2),
        ("t", "hello"),
        ("v", "abd"),
        ("c", "ac"),
        ("b", False),
        ("d", "2026-01-03"),
        ("ts", "2026-01-02 03:04:06+00"),
        ("u", "6f1b6b0e-1c1f-4c0e-9f43-0a4b9a8d7c12"),
        ("raw", "\\x00fe"),
        ("j", '{"a": 2}'),
        ("jb", '{"a": 2}'),
        ("a", "{1,2,4}"),
        ("x", "<a>2</a>"),
        ("p", "(1,3)"),
        # Equal to Postgres's =, and another value: a month is not always 30 days.
        ("i", "30 days"),
    ],
)
def test_a_change_in_any_kind_of_column_rewrites_the_row(pg_config, column, value):
    _typed(pg_config, _EVERY_VALUE)
    assert _counts(_typed(pg_config, {**_EVERY_VALUE, column: value})) == (0, 1, 0)


def test_a_numeric_written_with_another_scale_is_the_same_value(pg_config):
    _typed(pg_config, _EVERY_VALUE)
    assert _counts(_typed(pg_config, {**_EVERY_VALUE, "n": "12.5"})) == (0, 0, 0)


def test_a_change_of_case_is_written_to_a_column_whose_collation_ignores_case(pg_config):
    # The table is the user's own, its column under a collation that calls 'Alice' and 'alice' equal.
    _exec(
        pg_config,
        "CREATE COLLATION ignores_case (provider = icu, locale = 'und-u-ks-level2', deterministic = false)",
        "CREATE TABLE users (id integer PRIMARY KEY, name text COLLATE ignores_case)",
    )
    dest = _prepared_dest(pg_config, [_rec(1, "Alice")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
        _restage(dest, [_rec(1, "alice")])
        again = dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
        _restage(dest, [_rec(1, "alice")])
        same = dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert (again.records_updated, same.records_updated) == (1, 0)
    assert _rows(pg_config, "SELECT name::bytea FROM users")[0][0].tobytes() == b"alice"


def test_a_table_of_only_its_key_writes_nothing_for_a_key_it_has(pg_config):
    schema = SourceSchema(stream="users", columns={"id": "integer"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        for _ in range(2):
            dest.prepare_staging_table(STAGING, "users", schema, PK)
            dest.write_staging(
                STAGING,
                iter(
                    [
                        Record(stream="users", data={"id": 1}, extracted_at=datetime.now(timezone.utc)),
                    ]
                ),
            )
            result = dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert _counts(result) == (0, 0, 0)


def test_a_row_marked_deleted_that_comes_back_unchanged_is_live_again(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice"), _rec(2, "Bob")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.SOFT_DELETE)
        _restage(dest, [_rec(1, "Alice")])
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.SOFT_DELETE)
        _restage(dest, [_rec(1, "Alice"), _rec(2, "Bob")])
        back = dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.SOFT_DELETE)
    finally:
        dest.close()
    assert _counts(back) == (0, 1, 0)
    assert _rows(pg_config, "SELECT id FROM users WHERE _deleted_at IS NULL ORDER BY id") == [(1,), (2,)]


def test_a_change_batch_writes_nothing_for_a_change_the_table_already_has(pg_config):
    # A batch replayed after a lost checkpoint, or an update to a column the pipeline doesn't copy.
    ts1 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    ts2 = datetime(2026, 2, 2, tzinfo=timezone.utc)
    dest = _prepared_dest(pg_config, [_ts_rec(1, "Alice", ts1, Operation.INSERT)])
    try:
        dest.apply_changes(STAGING, "users", PK, DeleteStrategy.SOFT_DELETE)
        before = _stamps(pg_config)
        _restage(dest, [_ts_rec(1, "Alice", ts2, Operation.UPDATE), _ts_rec(2, "Bob", ts2, Operation.INSERT)])
        again = dest.apply_changes(STAGING, "users", PK, DeleteStrategy.SOFT_DELETE)
        _restage(dest, [_ts_rec(1, "Alice", ts2, Operation.DELETE)])
        dest.apply_changes(STAGING, "users", PK, DeleteStrategy.SOFT_DELETE)
        _restage(dest, [_ts_rec(1, "Alice", ts2, Operation.INSERT)])
        back = dest.apply_changes(STAGING, "users", PK, DeleteStrategy.SOFT_DELETE)
    finally:
        dest.close()
    assert _counts(again) == (1, 0, 0) and before[2] == ts1
    assert _counts(back) == (0, 1, 0)
    assert _rows(pg_config, "SELECT _deleted_at FROM users WHERE id = 1") == [(None,)]


def test_append_counts_only_new_keys_as_inserted(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.APPEND, DeleteStrategy.IGNORE)
        _restage(dest, [_rec(1, "Alice"), _rec(2, "Bob")])
        result = dest.merge_to_final(STAGING, "users", PK, WriteMode.APPEND, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert _counts(result) == (1, 0, 0)
    assert result.records_skipped == 1


def test_replace_counts_the_rows_it_truncated_as_deleted(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice"), _rec(2, "Bob")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.REPLACE, DeleteStrategy.IGNORE)
        _restage(dest, [_rec(3, "Cara")])
        result = dest.merge_to_final(STAGING, "users", PK, WriteMode.REPLACE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert _counts(result) == (1, 0, 2)


def test_hard_delete_counts_the_keys_it_removed(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice"), _rec(2, "Bob"), _rec(3, "Cara")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.HARD_DELETE)
        _restage(dest, [_rec(1, "Alice")])
        result = dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.HARD_DELETE)
    finally:
        dest.close()
    assert _counts(result) == (0, 0, 2)


def test_soft_delete_counts_newly_marked_rows_only(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice"), _rec(2, "Bob")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.SOFT_DELETE)
        _restage(dest, [_rec(1, "Alice")])
        marked = dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.SOFT_DELETE)
        _restage(dest, [_rec(1, "Alice")])
        again = dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.SOFT_DELETE)
    finally:
        dest.close()
    assert _counts(marked) == (0, 0, 1)
    # Already marked: the IS NULL guard leaves it alone, so it isn't deleted twice.
    assert _counts(again) == (0, 0, 0)


def test_apply_changes_counts_inserts_updates_and_deletes(pg_config):
    dest = _prepared_dest(
        pg_config,
        [
            _rec(1, "Alice", operation=Operation.INSERT),
            _rec(2, "Bob", operation=Operation.INSERT),
        ],
    )
    try:
        first = dest.apply_changes(STAGING, "users", PK, DeleteStrategy.HARD_DELETE)
        _restage(
            dest,
            [
                _rec(1, "Alicia", operation=Operation.UPDATE),
                _rec(2, "Bob", operation=Operation.DELETE),
                _rec(3, "Cara", operation=Operation.INSERT),
            ],
        )
        second = dest.apply_changes(STAGING, "users", PK, DeleteStrategy.HARD_DELETE)
    finally:
        dest.close()
    assert _counts(first) == (2, 0, 0)
    assert _counts(second) == (1, 1, 1)


def test_apply_changes_counts_a_source_truncate_as_deletes(pg_config):
    dest = _prepared_dest(
        pg_config,
        [
            _rec(1, "Alice", operation=Operation.INSERT),
            _rec(2, "Bob", operation=Operation.INSERT),
        ],
    )
    try:
        dest.apply_changes(STAGING, "users", PK, DeleteStrategy.HARD_DELETE)
        _restage(
            dest,
            [
                Record(stream="users", data={}, extracted_at=datetime.now(timezone.utc), operation=Operation.TRUNCATE),
                _rec(5, "Eve", operation=Operation.INSERT),
            ],
        )
        result = dest.apply_changes(STAGING, "users", PK, DeleteStrategy.HARD_DELETE)
    finally:
        dest.close()
    assert _counts(result) == (1, 0, 2)
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {5: "Eve"}


def test_apply_changes_ignore_counts_no_deletes(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice", operation=Operation.INSERT)])
    try:
        dest.apply_changes(STAGING, "users", PK, DeleteStrategy.IGNORE)
        _restage(dest, [_rec(1, "Alice", operation=Operation.DELETE)])
        result = dest.apply_changes(STAGING, "users", PK, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert _counts(result) == (0, 0, 0)


# Rebuilding a column whose type changed incompatibly (TypeChangePolicy.REBUILD) ------------

REBUILD = TypeChangePolicy.REBUILD


def _prepare_with(pg_config, schema, policy=REBUILD, pk=PK):
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        return dest.prepare_staging_table(STAGING, "users", schema, pk, type_change=policy)
    finally:
        dest.close()


def _comment(pg_config, table, col):
    return _rows(
        pg_config,
        f"SELECT col_description('{table}'::regclass, attnum) FROM pg_attribute "
        f"WHERE attrelid = '{table}'::regclass AND attname = '{col}'",
    )[0][0]


def _kept(col):
    from ferryman.connectors.destinations.postgres import _kept_name

    return _kept_name(col, set())


def test_stop_names_the_fix_and_changes_nothing(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, val text)", "INSERT INTO users VALUES (1, 'x')")
    schema = SourceSchema(stream="users", columns={"id": "integer", "val": "integer"})
    with pytest.raises(PipelineConfigError, match="rebuild the column when its type changes"):
        _prepare_with(pg_config, schema, TypeChangePolicy.STOP)
    assert _col_type(pg_config, "users", "val") == "text"
    assert _rows(pg_config, "SELECT val FROM users") == [("x",)]


def test_rebuild_converts_in_place_when_every_value_round_trips(pg_config):
    _exec(
        pg_config,
        "CREATE TABLE users (id int PRIMARY KEY, val integer, born date)",
        "INSERT INTO users VALUES (1, 7, '2026-01-02'), (2, NULL, NULL)",
    )
    schema = SourceSchema(
        stream="users",
        columns={
            "id": "integer",
            "val": "text",
            "born": "timestamp without time zone",
        },
    )
    changes = _prepare_with(pg_config, schema)
    assert _col_type(pg_config, "users", "val") == "text"
    assert _col_type(pg_config, "users", "born") == "timestamp without time zone"
    assert sorted(_rows(pg_config, "SELECT id, val, born::text FROM users")) == [
        (1, "7", "2026-01-02 00:00:00"),
        (2, None, None),
    ]
    assert {c["column"]: c["change"] for c in changes.changes} == {"val": "converted", "born": "converted"}
    assert changes.refill == []


def test_rebuild_reads_a_timestamp_as_utc_when_it_gains_a_zone(pg_config):
    _exec(pg_config, "ALTER DATABASE test SET timezone TO 'America/New_York'")
    _exec(
        pg_config,
        "CREATE TABLE users (id int PRIMARY KEY, at timestamp)",
        "INSERT INTO users VALUES (1, '2026-01-02 03:04:05')",
    )
    try:
        _prepare_with(
            pg_config,
            SourceSchema(
                stream="users",
                columns={
                    "id": "integer",
                    "at": "timestamp with time zone",
                },
            ),
        )
    finally:
        _exec(pg_config, "ALTER DATABASE test RESET timezone")
    assert _rows(pg_config, "SELECT to_char(at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS') FROM users") == [
        ("2026-01-02 03:04:05",),
    ]


@pytest.mark.parametrize(
    "before, after, stored",
    [
        ("text", "integer", "'abc'"),  # doesn't convert
        ("text", "integer", "'007'"),  # converts, but not back to itself
        ("numeric(10,2)", "integer", "1.50"),  # rounds
        ("character varying(10)", "character(20)", "'ab'"),  # pads
        ("jsonb", "integer", "'{}'"),  # no cast at all
    ],
)
def test_rebuild_keeps_values_it_cannot_convert_unchanged(pg_config, before, after, stored):
    _exec(
        pg_config,
        f"CREATE TABLE users (id int PRIMARY KEY, val {before} NOT NULL)",
        f"INSERT INTO users VALUES (1, {stored})",
    )
    original = _rows(pg_config, "SELECT val::text FROM users")
    schema = SourceSchema(stream="users", columns={"id": "integer", "val": after})

    changes = _prepare_with(pg_config, schema)

    kept = _kept("val")
    assert _col_type(pg_config, "users", "val") == after
    assert _col_type(pg_config, "users", kept) == before
    assert _rows(pg_config, f"SELECT {kept}::text, val FROM users") == [(original[0][0], None)]
    assert changes.changes == [
        {"column": "val", "change": "kept_as", "from": before, "to": after, "kept_as": kept},
    ]
    assert changes.refill == ["val"]
    # The kept column is Ferryman's own, so it isn't reported as missing from the source.
    assert changes.not_in_source == []
    assert _comment(pg_config, "users", kept).startswith("DataRoute: kept")
    assert _comment(pg_config, "users", "val").startswith("DataRoute: refilling")


def test_rebuild_refills_under_append_and_clears_its_marker(pg_config):
    # APPEND never rewrites an existing row, so the merge fills the rebuilt column itself, only
    # where it is NULL; the row's other columns stay as they were written.
    _exec(
        pg_config,
        "CREATE TABLE users (id int PRIMARY KEY, name text, val text)",
        "INSERT INTO users VALUES (1, 'Old', 'abc')",
    )
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": "text", "val": "integer"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        changes = dest.prepare_staging_table(STAGING, "users", schema, PK, type_change=REBUILD)
        dest.write_staging(
            STAGING,
            iter(
                [
                    Record(
                        stream="users", data={"id": 1, "name": "New", "val": 5}, extracted_at=datetime.now(timezone.utc)
                    ),
                    Record(
                        stream="users", data={"id": 2, "name": "Bob", "val": 6}, extracted_at=datetime.now(timezone.utc)
                    ),
                ]
            ),
        )
        result = dest.merge_to_final(
            STAGING, "users", PK, WriteMode.APPEND, DeleteStrategy.IGNORE, refill=changes.refill
        )
    finally:
        dest.close()
    assert sorted(_rows(pg_config, f"SELECT id, name, val, {_kept('val')} FROM users")) == [
        (1, "Old", 5, "abc"),
        (2, "Bob", 6, None),
    ]
    assert (result.records_inserted, result.records_updated) == (1, 1)
    assert _comment(pg_config, "users", "val") is None
    assert _prepare_with(pg_config, schema).refill == []


def test_a_rebuild_still_owed_is_found_again_by_the_next_run(pg_config):
    # The marker lives with the table: a run that died after the change still refills.
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, val text)", "INSERT INTO users VALUES (1, 'abc')")
    schema = SourceSchema(stream="users", columns={"id": "integer", "val": "integer"})
    assert _prepare_with(pg_config, schema).refill == ["val"]
    again = _prepare_with(pg_config, schema)
    assert again.refill == ["val"]
    assert again.changes == []


def test_a_cdc_snapshot_settles_a_rebuild_and_a_change_batch_does_not(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, val text)", "INSERT INTO users VALUES (1, 'abc')")
    schema = SourceSchema(stream="users", columns={"id": "integer", "val": "integer"})
    for full_snapshot, marker in ((False, "DataRoute: refilling"), (True, None)):
        dest = PostgresDestination()
        dest.connect(pg_config)
        try:
            changes = dest.prepare_staging_table(STAGING, "users", schema, PK, type_change=REBUILD)
            dest.write_staging(
                STAGING,
                iter(
                    [
                        Record(
                            stream="users",
                            data={"id": 1, "val": 9},
                            extracted_at=datetime.now(timezone.utc),
                            operation=Operation.INSERT,
                        )
                    ]
                ),
            )
            dest.apply_changes(
                STAGING, "users", PK, DeleteStrategy.IGNORE, full_snapshot=full_snapshot, refill=changes.refill
            )
        finally:
            dest.close()
        comment = _comment(pg_config, "users", "val")
        assert (comment or "").startswith(marker or "\0") if marker else comment is None
    assert _rows(pg_config, "SELECT val FROM users") == [(9,)]


def test_rebuild_never_touches_a_key_column(pg_config):
    _exec(pg_config, "CREATE TABLE users (id text PRIMARY KEY, name text)")
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": "text"})
    with pytest.raises(PipelineConfigError, match="part of the primary key"):
        _prepare_with(pg_config, schema)
    assert _col_type(pg_config, "users", "id") == "text"


def test_rebuild_refuses_a_column_a_view_reads(pg_config):
    _exec(
        pg_config,
        "CREATE TABLE users (id int PRIMARY KEY, val text)",
        "INSERT INTO users VALUES (1, 'abc')",
        "CREATE VIEW users_v AS SELECT id, val FROM users",
    )
    schema = SourceSchema(stream="users", columns={"id": "integer", "val": "integer"})
    try:
        with pytest.raises(PipelineConfigError, match="a view uses the column"):
            _prepare_with(pg_config, schema)
    finally:
        _exec(pg_config, "DROP VIEW users_v")
    assert _col_type(pg_config, "users", "val") == "text"


def test_changes_are_reported(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, name varchar(10), gone text, nn text NOT NULL)")
    schema = SourceSchema(
        stream="users",
        columns={"id": "integer", "name": "character varying(20)", "nn": "text", "email": "text"},
    )
    changes = _prepare_with(pg_config, schema, TypeChangePolicy.STOP)
    assert changes.changes == [
        {"column": "name", "change": "widened", "from": "character varying(10)", "to": "character varying(20)"},
        {"column": "email", "change": "added", "to": "text"},
        {"column": "nn", "change": "not_null_dropped"},
    ]
    assert changes.not_in_source == ["gone"]
    assert changes.refill == []


def test_a_new_table_reports_no_changes(pg_config):
    changes = _prepare_with(pg_config, SCHEMA)
    assert (changes.changes, changes.refill, changes.not_in_source) == ([], [], [])


def test_kept_names_fit_postgres_and_never_collide():
    from datetime import date

    from ferryman.connectors.destinations.postgres import _kept_name

    day = date(2026, 10, 28)
    assert _kept_name("price", set(), day) == "price_before_20261028"
    assert _kept_name("price", {"price_before_20261028"}, day) == "price_before_20261028_2"
    long = "é" * 40  # 80 bytes
    name = _kept_name(long, set(), day)
    assert len(name.encode()) <= 63 and name.endswith("_before_20261028")
    assert name.encode().decode() == name


def _key_merge(pg_config, pk, rows, not_null=frozenset()):
    schema = SourceSchema(
        stream="users", columns={"id": "integer", "region": "text", "name": "text"}, not_null=set(not_null)
    )
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        changes = dest.prepare_staging_table(STAGING, "users", schema, pk)
        dest.write_staging(
            STAGING, iter(Record(stream="users", data=r, extracted_at=datetime.now(timezone.utc)) for r in rows)
        )
        dest.merge_to_final(STAGING, "users", pk, WriteMode.MERGE, DeleteStrategy.IGNORE)
        return changes
    finally:
        dest.close()


def _primary_key(pg_config, table):
    rows = _rows(
        pg_config,
        "SELECT pg_get_constraintdef(con.oid) FROM pg_constraint con JOIN pg_class c ON c.oid = con.conrelid "
        f"WHERE c.relname = '{table}' AND con.contype = 'p'",
    )
    return rows[0][0] if rows else None


def test_an_edited_key_replaces_the_primary_key_the_old_one_made(pg_config):
    # #133: the table Ferryman made with PRIMARY KEY (id) kept it after the key became
    # (id, region), and every merge then failed on users_pkey and was retried until retries ran out.
    _key_merge(pg_config, ["id"], [{"id": 1, "region": "eu", "name": "a"}], not_null={"id", "region"})
    assert _primary_key(pg_config, "users") == "PRIMARY KEY (id)"

    changes = _key_merge(
        pg_config,
        ["id", "region"],
        [{"id": 1, "region": "eu", "name": "a"}, {"id": 1, "region": "us", "name": "b"}],
        not_null={"id", "region"},
    )

    assert _primary_key(pg_config, "users") is None
    assert {"column": "id, region", "change": "key_replaced", "from": "id", "to": "id, region"} in changes.changes
    assert any("(id, region)" in d for _, d in _unique_indexes(pg_config, "users"))
    assert _rows(pg_config, "SELECT id, region, name FROM users ORDER BY region") == [(1, "eu", "a"), (1, "us", "b")]


def test_a_column_that_leaves_the_key_follows_the_source_s_null_again(pg_config):
    # The key goes first: Postgres refuses to drop NOT NULL from a column a primary key holds.
    _key_merge(pg_config, ["id"], [{"id": 1, "region": "eu", "name": "a"}], not_null={"id", "region"})

    changes = _key_merge(pg_config, ["region"], [{"id": None, "region": "us", "name": "b"}], not_null={"region"})

    assert {"column": "id", "change": "not_null_dropped"} in changes.changes
    assert _rows(pg_config, "SELECT id, region FROM users ORDER BY region") == [(1, "eu"), (None, "us")]


def test_a_key_within_the_old_primary_key_keeps_it(pg_config):
    # Unique on (id) is unique on (id, region) too: the old key never rejects a row.
    _key_merge(pg_config, ["id", "region"], [{"id": 1, "region": "eu", "name": "a"}], not_null={"id", "region"})

    changes = _key_merge(pg_config, ["id"], [{"id": 2, "region": "eu", "name": "b"}], not_null={"id", "region"})

    assert _primary_key(pg_config, "users") == "PRIMARY KEY (id, region)"
    assert not [c for c in changes.changes if c["change"] == "key_replaced"]


def test_a_column_that_leaves_the_key_and_takes_null_replaces_the_old_primary_key(pg_config):
    # (id) is within (id, region), but region may now be NULL, which a PRIMARY KEY column never
    # takes: kept, the key refused DROP NOT NULL and every run failed on it.
    _key_merge(pg_config, ["id", "region"], [{"id": 1, "region": "eu", "name": "a"}], not_null={"id", "region"})

    changes = _key_merge(pg_config, ["id"], [{"id": 2, "region": None, "name": "b"}], not_null={"id"})

    assert _primary_key(pg_config, "users") is None
    assert {"column": "id", "change": "key_replaced", "from": "id, region", "to": "id"} in changes.changes
    assert {"column": "region", "change": "not_null_dropped"} in changes.changes
    assert _rows(pg_config, "SELECT id, region FROM users ORDER BY id") == [(1, "eu"), (2, None)]


def test_a_key_changed_and_back_drops_the_unique_index_of_the_key_between(pg_config):
    # (id, region) to (id) kept the primary key and added a unique index on (id); back to
    # (id, region), the primary key covered the key again, and that index went on refusing rows
    # sharing an id.
    both = {"id", "region"}
    _key_merge(pg_config, ["id", "region"], [{"id": 1, "region": "eu", "name": "a"}], not_null=both)
    _key_merge(pg_config, ["id"], [{"id": 1, "region": "eu", "name": "a"}], not_null=both)

    _key_merge(
        pg_config,
        ["id", "region"],
        [{"id": 1, "region": "eu", "name": "a"}, {"id": 1, "region": "us", "name": "b"}],
        not_null=both,
    )

    assert _primary_key(pg_config, "users") == "PRIMARY KEY (id, region)"
    assert not [d for _, d in _unique_indexes(pg_config, "users") if "(id)" in d]
    assert _rows(pg_config, "SELECT id, region FROM users ORDER BY region") == [(1, "eu"), (1, "us")]


def test_a_key_index_with_included_columns_is_kept(pg_config):
    # INCLUDE columns aren't part of the index's key: one on (id) INCLUDE (name) is the key's.
    both = {"id", "region"}
    _key_merge(pg_config, ["id", "region"], [{"id": 1, "region": "eu", "name": "a"}], not_null=both)
    _key_merge(pg_config, ["id"], [{"id": 1, "region": "eu", "name": "a"}], not_null=both)
    (index,) = [n for n, d in _unique_indexes(pg_config, "users") if d.endswith("(id)")]
    _exec(pg_config, f"DROP INDEX {index}; CREATE UNIQUE INDEX {index} ON users (id) INCLUDE (name)")

    _key_merge(pg_config, ["id"], [{"id": 2, "region": "eu", "name": "b"}], not_null=both)

    assert [d for n, d in _unique_indexes(pg_config, "users") if n == index][0].endswith("(id) INCLUDE (name)")


def test_a_row_without_a_value_in_a_replaced_key_is_a_config_error(pg_config):
    # The unique index on the new key takes any number of NULLs, and ON CONFLICT never matches
    # them: the row was inserted again on every run. A table made here refuses it through its
    # primary key's NOT NULL.
    _key_merge(pg_config, ["id"], [{"id": 1, "region": "eu", "name": "a"}], not_null={"id"})

    with pytest.raises(PipelineConfigError, match=r"no value in region, part of the pipeline's key"):
        _key_merge(pg_config, ["id", "region"], [{"id": 2, "region": None, "name": "b"}], not_null={"id"})
    assert _rows(pg_config, "SELECT id, region FROM users") == [(1, "eu")]


def test_an_old_primary_key_something_depends_on_is_a_config_error(pg_config):
    _key_merge(pg_config, ["id"], [{"id": 1, "region": "eu", "name": "a"}], not_null={"id", "region"})
    _exec(pg_config, "CREATE TABLE orders (user_id int REFERENCES users (id))")

    with pytest.raises(PipelineConfigError, match=r"public\.users's primary key \(id\).*foreign key"):
        _key_merge(pg_config, ["id", "region"], [{"id": 1, "region": "us", "name": "b"}], not_null={"id", "region"})
    assert _primary_key(pg_config, "users") == "PRIMARY KEY (id)"


def test_a_column_missing_from_staging_keeps_its_values(pg_config):
    # One the pipeline stopped copying (#210), or that left the source: a row updated without it
    # keeps its value, and a row inserted since has none.
    wide = SourceSchema(stream="users", columns={"id": "integer", "name": "text", "secret": "text"})
    first = Record(
        stream="users", data={"id": 1, "name": "Ada", "secret": "s1"}, extracted_at=datetime.now(timezone.utc)
    )
    for schema, records in ((wide, [first]), (SCHEMA, [_rec(1, "Ann"), _rec(2, "Bo")])):
        dest = _prepared_dest(pg_config, records, schema=schema)
        try:
            dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
        finally:
            dest.close()
    assert _rows(pg_config, "SELECT id, name, secret FROM users ORDER BY id") == [(1, "Ann", "s1"), (2, "Bo", None)]


# --- the catalog (#214) -------------------------------------------------------------------------


def _catalog(pg_config):
    dest = PostgresDestination()
    dest.connect_for_namespaces(dict(pg_config))
    return dest


def test_the_catalog_describes_a_table_and_knows_one_it_lacks(pg_config):
    _exec(
        pg_config,
        "CREATE TABLE public.orders (region text, id int, note varchar(20), PRIMARY KEY (id, region))",
        "INSERT INTO public.orders VALUES ('eu', 1, NULL)",
        "ANALYZE public.orders",
    )
    dest = _catalog(pg_config)
    try:
        table = dest.describe_table("public", "orders")
        assert dest.describe_table("public", "gone") is None
    finally:
        dest.close()
    assert [(c.name, c.type, c.nullable) for c in table.columns] == [
        ("region", "text", False),
        ("id", "integer", False),
        ("note", "varchar(20)", True),
    ]
    assert table.key == ["id", "region"]  # the key's order, not the table's
    assert table.rows == 1 and table.bytes > 0


def test_the_catalog_reads_include_keys_not_null_domains_and_partitioned_sizes(pg_config):
    _exec(
        pg_config,
        "CREATE DOMAIN public.required_text AS text NOT NULL",
        "CREATE TABLE public.notes (id int, note public.required_text, PRIMARY KEY (id) INCLUDE (note))",
        "CREATE TABLE public.events (id int, at date, payload text) PARTITION BY RANGE (at)",
        "CREATE TABLE public.events_2026 PARTITION OF public.events FOR VALUES FROM ('2026-01-01') TO ('2027-01-01')",
        "INSERT INTO public.events SELECT g, '2026-06-01', repeat('x', 200) FROM generate_series(1, 500) g",
    )
    dest = _catalog(pg_config)
    try:
        notes = dest.describe_table("public", "notes")
        events = dest.describe_table("public", "events")
    finally:
        dest.close()
    assert notes.key == ["id"]
    # A column of a NOT NULL domain refuses nulls, though its own attnotnull is false.
    assert [(c.name, c.nullable) for c in notes.columns] == [("id", False), ("note", False)]
    # Its rows live in its partition: measured on the parent alone it was 0 bytes.
    assert events.bytes > 8192


def test_the_catalog_shows_postgres_types_by_their_short_names(pg_config):
    _exec(
        pg_config,
        "CREATE TABLE public.kinds (a character(2), b character varying, c timestamp(3) with time zone, "
        "d timestamp without time zone, e time with time zone, f double precision, g bit varying(8), "
        "h character varying(10)[], i numeric(10,2), j interval year to month)",
    )
    dest = _catalog(pg_config)
    try:
        table = dest.describe_table("public", "kinds")
    finally:
        dest.close()
    assert [c.type for c in table.columns] == [
        "char(2)",
        "varchar",
        "timestamptz(3)",
        "timestamp",
        "timetz",
        "float8",
        "varbit(8)",
        "varchar(10)[]",
        "numeric(10,2)",
        "interval year to month",
    ]


def test_the_catalog_never_shows_where_ferrymans_own_tables_live(pg_config, monkeypatch):
    _as_control_plane(monkeypatch, pg_config, allow=True)
    _exec(pg_config, "CREATE TABLE dst.facts (id int)")
    dest = _catalog(pg_config)
    try:
        with pytest.raises(PipelineConfigError, match="Ferryman's own tables"):
            dest.describe_table("public", "alembic_version")
        assert dest.describe_table("dst", "facts") is not None
    finally:
        dest.close()


@pytest.mark.parametrize(
    "declared",
    [
        "integer",
        "numeric(10,2)",
        "numeric(5,-2)",
        "character varying(50)",
        "CHARACTER VARYING ( 50 )",
        "timestamp(3) without time zone",
        "timestamp with time zone",
        "time(3) with time zone",
        "interval(3)",
        "integer[]",
        "character varying(10)[]",
        " double precision ",
    ],
)
def test_a_built_in_type_is_declared_as_the_source_wrote_it(declared):
    from ferryman.connectors.destinations.postgres import _ddl_type

    assert _ddl_type(declared) == declared


@pytest.mark.parametrize(
    "declared",
    [
        "numeric(1)); DROP TABLE users; --",
        "integer; DROP TABLE users",
        "integer DEFAULT 1",
        'text COLLATE "C"',
        "character varying(50) NOT NULL",
        "numeric(1,2,3)",
        "numeric(1) (2)",
        "integer with time zone",
        "integer\n; DROP TABLE users",
        "numeric(١)",
        "mood",
        "public.mood",
        "interval year to month",
        "integer[][]",
        "",
    ],
)
def test_anything_but_a_whole_built_in_type_is_declared_as_text(declared):
    from ferryman.connectors.destinations.postgres import _ddl_type

    assert _ddl_type(declared) == "text"


def test_a_long_run_of_spaces_is_refused_at_once():
    # The pattern took spaces in four overlapping places and backtracked through them for
    # seconds before refusing (review of #338).
    import time

    from ferryman.connectors.destinations.postgres import _ddl_type

    started = time.monotonic()
    for spaces in (90, 5000):
        assert _ddl_type("integer" + " " * spaces + "!") == "text"
        assert _ddl_type("character" + " " * spaces + "varying" + " " * spaces + "!") == "text"
    assert time.monotonic() - started < 0.5
    assert _ddl_type("integer" + " " * 200) == "text"


def test_a_type_string_that_carries_statements_creates_a_text_column_and_runs_none(pg_config):
    # The source's type string goes into DDL as SQL (#327): a check of its first word let the
    # rest of it run.
    _exec(pg_config, "CREATE TABLE victim (a int)")
    schema = SourceSchema(
        stream="users",
        columns={
            "id": "integer",
            "name": "numeric(1)); DROP TABLE IF EXISTS victim; CREATE TABLE IF NOT EXISTS pwned (a int",
        },
    )
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", schema, PK)
    finally:
        dest.close()

    assert _col_type(pg_config, "users", "name") == "text"
    tables = {r[0] for r in _rows(pg_config, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
    assert "victim" in tables and "pwned" not in tables


def _prepare_table(pg_config, table="users", schema=SCHEMA, pk=PK):
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        return dest.prepare_staging_table(STAGING, table, schema, pk)
    finally:
        dest.close()


@pytest.mark.parametrize(
    "ddl, kind",
    [
        ("CREATE VIEW users AS SELECT * FROM base", "a view"),
        ("CREATE MATERIALIZED VIEW users AS SELECT * FROM base", "a materialized view"),
        ("CREATE INDEX users ON base (name)", "an index"),
        ("CREATE SEQUENCE users", "a sequence"),
        ("CREATE TYPE users AS (id int, name text)", "a type"),
    ],
)
def test_a_target_name_held_by_something_that_is_not_a_table_is_a_config_error(pg_config, ddl, kind):
    # Each was taken for an existing table and altered (#328): WrongObjectType, FAILED and retried.
    _exec(pg_config, "CREATE TABLE base (id int PRIMARY KEY, name text)", ddl)
    with pytest.raises(PipelineConfigError, match=f"public.users is {kind}: name another destination table"):
        _prepare_table(pg_config)


def test_an_identity_column_the_source_lacks_keeps_its_not_null_and_the_run_goes_on(pg_config):
    # DROP NOT NULL on it failed every run of a table someone added a row number to.
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, name text, row_no bigint GENERATED ALWAYS AS IDENTITY)")
    dest = _prepared_dest(pg_config, [_rec(1, "a"), _rec(2, "b")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert _rows(pg_config, "SELECT id, name, row_no IS NOT NULL FROM users ORDER BY id") == [
        (1, "a", True),
        (2, "b", True),
    ]


def test_a_deferrable_key_is_a_config_error_naming_the_constraint(pg_config):
    # ON CONFLICT refuses a deferrable constraint as its arbiter, and a second index doesn't help.
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY DEFERRABLE, name text)")
    with pytest.raises(PipelineConfigError, match="constraint users_pkey is DEFERRABLE"):
        _prepare_table(pg_config)


def test_a_partitioned_table_whose_key_lacks_its_partition_column_is_a_config_error(pg_config):
    _exec(
        pg_config,
        "CREATE TABLE users (id int, name text, region text) PARTITION BY LIST (region)",
        "CREATE TABLE users_a PARTITION OF users DEFAULT",
    )
    with pytest.raises(
        PipelineConfigError, match="partitioned table's key must include the columns it is partitioned by"
    ):
        _prepare_table(pg_config)


@pytest.mark.parametrize("stored", ["abc", "12"])
@pytest.mark.parametrize(
    "ddl, what",
    [
        (
            "ALTER TABLE users ADD COLUMN val_len int GENERATED ALWAYS AS (length(val)) STORED",
            "default value for column val_len",
        ),
        (
            "CREATE TRIGGER users_t BEFORE UPDATE OF val ON users FOR EACH ROW EXECUTE FUNCTION suppress_redundant_updates_trigger()",
            "trigger users_t",
        ),
        (
            "ALTER TABLE users ENABLE ROW LEVEL SECURITY; CREATE POLICY users_p ON users USING (val <> 'x')",
            "policy users_p",
        ),
    ],
)
def test_rebuild_refuses_a_column_anything_else_reads(pg_config, ddl, what, stored):
    # A rename left a generated column reading the kept values for good, NULL for every new row;
    # with values that convert, the in-place change failed on each as FAILED (#329).
    _exec(
        pg_config, "CREATE TABLE users (id int PRIMARY KEY, val text)", f"INSERT INTO users VALUES (1, '{stored}')", ddl
    )
    schema = SourceSchema(stream="users", columns={"id": "integer", "val": "integer"})
    with pytest.raises(PipelineConfigError, match=f"and {what}.* uses the column. Drop or change it"):
        _prepare_with(pg_config, schema)
    assert _col_type(pg_config, "users", "val") == "text"


def test_rebuild_says_so_when_the_database_refuses_the_change_for_another_reason(pg_config):
    # An index the new type has no ordering for: not a dependent the catalog query names.
    _exec(
        pg_config,
        "CREATE TABLE users (id int PRIMARY KEY, val text)",
        "INSERT INTO users VALUES (1, '12')",
        "CREATE INDEX users_val ON users (val)",
    )
    schema = SourceSchema(stream="users", columns={"id": "integer", "val": "json"})
    with pytest.raises(PipelineConfigError, match="the database refused to change the column"):
        _prepare_with(pg_config, schema)
    assert _col_type(pg_config, "users", "val") == "text"


def test_two_long_columns_rebuilt_in_one_run_get_kept_names_of_their_own(pg_config):
    a = "measurement_of_the_ambient_temperature_in_the_warehouse_zone_a"
    b = "measurement_of_the_ambient_temperature_in_the_warehouse_zone_b"
    _exec(
        pg_config,
        f'CREATE TABLE users (id int PRIMARY KEY, "{a}" text, "{b}" text)',
        "INSERT INTO users VALUES (1, 'abc', 'def')",
    )
    schema = SourceSchema(stream="users", columns={"id": "integer", a: "integer", b: "integer"})
    changes = _prepare_with(pg_config, schema).changes
    kept = [c["kept_as"] for c in changes if c["change"] == "kept_as"]
    assert len(kept) == 2 and len(set(kept)) == 2 and kept[1].endswith("_2")
    assert set(kept) <= _cols(pg_config, "users")


def test_an_empty_schema_setting_is_the_default_schema(pg_config):
    # effective_namespace reads "" as public (the collision check, the Catalog, the wizard) while
    # the connector used the empty name, and every statement failed (#330).
    dest = PostgresDestination()
    dest.connect({**pg_config, "schema": ""})
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    finally:
        dest.close()
    assert _rows(pg_config, "SELECT schemaname FROM pg_tables WHERE tablename = 'users'") == [("public",)]


def test_drop_final_table_gives_up_on_a_lock_instead_of_hanging(pg_config):
    # Deleting a pipeline with its table waited without limit behind a session reading the
    # table, and every new reader queued behind the waiting drop (#331).
    import time

    dest = PostgresDestination()
    dest.connect(pg_config)
    reader = psycopg2.connect(**pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        with reader.cursor() as cur:
            cur.execute("SELECT count(*) FROM public.users")  # holds ACCESS SHARE
        started = time.monotonic()
        with pytest.raises(RuntimeError, match="another session is using the table"):
            dest.drop_final_table("users")
        assert time.monotonic() - started < 15
        assert _rows(pg_config, "SELECT to_regclass('public.users')")[0][0] is not None
        reader.rollback()
        dest.drop_final_table("users")
        assert _rows(pg_config, "SELECT to_regclass('public.users')")[0][0] is None
    finally:
        reader.close()
        dest.close()


def test_the_catalog_shows_the_key_of_a_table_whose_key_is_ferrymans_index(pg_config):
    # A table that existed without a primary key gets Ferryman's unique index, the key the
    # pipeline dedups on; the Catalog showed it as having no key (#333).
    _exec(pg_config, "CREATE TABLE users (name text, id int)")
    _prepare_table(pg_config)
    dest = _catalog(pg_config)
    try:
        assert dest.describe_table("public", "users").key == ["id"]
    finally:
        dest.close()


def test_the_catalog_shows_no_key_for_a_table_with_some_other_unique_index(pg_config):
    _exec(pg_config, "CREATE TABLE notes (id int, body text)", "CREATE UNIQUE INDEX notes_id ON notes (id)")
    dest = _catalog(pg_config)
    try:
        assert dest.describe_table("public", "notes").key == []
    finally:
        dest.close()


@pytest.mark.parametrize("ddl", ["CREATE TYPE users AS ENUM ('active')", "CREATE DOMAIN users AS text"])
def test_a_target_name_held_by_an_enum_or_a_domain_is_a_config_error(pg_config, ddl):
    # Neither is a relation, but a table's row type needs the name (review of #341).
    _exec(pg_config, ddl)
    try:
        with pytest.raises(PipelineConfigError, match="public.users is a type: name another destination table"):
            _prepare_table(pg_config)
    finally:
        _exec(pg_config, "DROP TYPE IF EXISTS users CASCADE", "DROP DOMAIN IF EXISTS users CASCADE")


def test_a_kept_name_never_takes_the_name_of_a_source_column_yet_to_be_added(pg_config):
    from ferryman.connectors.destinations.postgres import _kept_name

    clash = _kept_name("val", set())
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, val text)", "INSERT INTO users VALUES (1, 'abc')")
    schema = SourceSchema(stream="users", columns={"id": "integer", "val": "integer", clash: "text"})
    changes = _prepare_with(pg_config, schema).changes
    kept = [c["kept_as"] for c in changes if c["change"] == "kept_as"]
    assert kept == [f"{clash}_2"]
    assert {clash, f"{clash}_2", "val"} <= _cols(pg_config, "users")


@pytest.mark.parametrize(
    "delete, counts",
    [
        # inserted, updated, deleted, skipped
        (DeleteStrategy.HARD_DELETE, (1, 1, 1, 3)),
        (DeleteStrategy.SOFT_DELETE, (1, 1, 1, 3)),
        (DeleteStrategy.IGNORE, (1, 1, 0, 4)),
    ],
)
def test_a_change_batch_counts_the_events_that_wrote_nothing(pg_config, delete, counts):
    # #245: a change batch reported no skipped rows at all. It counts the events that wrote
    # nothing, as a full load does: here the unchanged update of 2, the insert of 4 its update
    # replaced, the delete of 9 the table never had, and under IGNORE the delete of 3 as well.
    first = _prepared_dest(pg_config, [_rec(1, "Ada"), _rec(2, "Bo"), _rec(3, "Cy")])
    try:
        first.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        first.close()
    dest = _prepared_dest(
        pg_config,
        [
            _rec(1, "Ada2", operation=Operation.UPDATE),
            _rec(2, "Bo", operation=Operation.UPDATE),
            _rec(4, "x", operation=Operation.INSERT),
            _rec(4, "y", operation=Operation.UPDATE),
            _rec(3, "Cy", operation=Operation.DELETE),
            _rec(9, "z", operation=Operation.DELETE),
        ],
    )
    try:
        result = dest.apply_changes(STAGING, "users", PK, delete)
    finally:
        dest.close()

    assert (result.records_inserted, result.records_updated, result.records_deleted, result.records_skipped) == counts


def test_the_rows_a_truncate_removes_are_not_taken_off_the_skipped_count(pg_config):
    # One event removes many: the update before it and the TRUNCATE itself wrote nothing.
    first = _prepared_dest(pg_config, [_rec(1, "Ada"), _rec(2, "Bo"), _rec(3, "Cy")])
    try:
        first.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        first.close()
    dest = _prepared_dest(
        pg_config,
        [
            _rec(1, "Ada2", operation=Operation.UPDATE),
            Record(stream="users", data={}, extracted_at=datetime.now(timezone.utc), operation=Operation.TRUNCATE),
            _rec(5, "Eve", operation=Operation.INSERT),
        ],
    )
    try:
        result = dest.apply_changes(STAGING, "users", PK, DeleteStrategy.HARD_DELETE)
    finally:
        dest.close()

    assert (result.records_inserted, result.records_deleted, result.records_skipped) == (1, 3, 2)


def test_a_delete_after_a_truncate_removes_nothing_of_its_own(pg_config):
    # Review of #355: the row is the TRUNCATE's to remove, so both events wrote nothing.
    first = _prepared_dest(pg_config, [_rec(1, "Ada")])
    try:
        first.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        first.close()
    dest = _prepared_dest(
        pg_config,
        [
            Record(stream="users", data={}, extracted_at=datetime.now(timezone.utc), operation=Operation.TRUNCATE),
            _rec(1, "Ada", operation=Operation.DELETE),
        ],
    )
    try:
        result = dest.apply_changes(STAGING, "users", PK, DeleteStrategy.HARD_DELETE)
    finally:
        dest.close()
    assert (result.records_inserted, result.records_deleted, result.records_skipped) == (0, 1, 2)


def test_seven_fractional_digits_are_held_as_six_and_never_altered_again(pg_config):
    # SQL Server's seventh digit (#264): Postgres keeps six. Declared as timestamp(7) it took the
    # column with a warning, and every run found it narrower than the source and altered it again.
    from ferryman.connectors.sources.azure_sql import _exact_value

    schema = SourceSchema(
        stream="users",
        columns={"id": "integer", "ts": "timestamp(7) without time zone", "t": "time(7) without time zone"},
    )
    assert _prepare_with(pg_config, schema).changes == []
    assert _col_type(pg_config, "users", "ts") == "timestamp without time zone"
    assert _col_type(pg_config, "users", "t") == "time without time zone"
    assert _prepare_with(pg_config, schema).changes == []
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", schema, PK)
        row = {"id": 1, "ts": _exact_value("2024-01-02 03:04:05.9999995"), "t": _exact_value("03:04:05.9999995")}
        dest.write_staging(STAGING, iter([Record(stream="users", data=row, extracted_at=datetime.now(timezone.utc))]))
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    # Cut, as the source always cut it, never rounded into the next second.
    assert _rows(pg_config, "SELECT ts::text, t::text FROM users") == [
        ("2024-01-02 03:04:05.999999", "03:04:05.999999")
    ]
    assert PostgresDestination.lossy_columns(schema.columns, ["ts"]) == [
        {
            "column": "ts",
            "kind": "FRACTION_CUT",
            "from": "timestamp(7) without time zone",
            "to": "timestamp without time zone",
            "key": True,
        },
        {
            "column": "t",
            "kind": "FRACTION_CUT",
            "from": "time(7) without time zone",
            "to": "time without time zone",
            "key": False,
        },
    ]
    assert PostgresDestination.lossy_columns({"n": "numeric", "ts": "timestamp(3) without time zone"}, []) == []


def _copy_error(context):
    from types import SimpleNamespace

    return SimpleNamespace(diag=SimpleNamespace(context=context))


def test_a_copy_failure_names_its_column_only_when_one_fits_the_header():
    # Review of #440: read from the CONTEXT's header, never the value, and never a guess.
    from ferryman.connectors.destinations.postgres import _copy_failed_column

    columns = ["id", "n", "name"]
    assert _copy_failed_column(_copy_error('COPY st, line 1, column n: "1x, column name: y"'), "st", columns) == "n"
    # A name holding ": " makes two columns fit; neither is named.
    two = _copy_error('COPY st, line 1, column n: "1x: bad"')
    assert _copy_failed_column(two, "st", ["n", 'n: "1x']) is None
    assert _copy_failed_column(_copy_error("something else"), "st", columns) is None
    assert _copy_failed_column(_copy_error('COPY other, line 1, column n: "x"'), "st", columns) is None


def _sql_dest(pg_config) -> PostgresDestination:
    dest = PostgresDestination()
    dest.connect(pg_config)
    return dest


def test_run_sql_runs_every_statement_and_commits(pg_config):
    _exec(pg_config, "CREATE TABLE orders (id int PRIMARY KEY, total int)", "INSERT INTO orders VALUES (1, 5), (2, 7)")
    dest = _sql_dest(pg_config)
    try:
        rows = dest.run_sql(
            "CREATE TABLE report AS SELECT sum(total) AS total FROM orders; "
            "INSERT INTO orders VALUES (3, 100 % 7); "
            "UPDATE orders SET total = total + 1"
        )
    finally:
        dest.close()
    # The last statement's count. And a % in the text is itself, never a placeholder.
    assert rows == 3
    assert _rows(pg_config, "SELECT total FROM report") == [(12,)]
    assert _rows(pg_config, "SELECT total FROM orders WHERE id = 3") == [(3,)]


def test_run_sql_reads_each_parameter_as_a_value_of_its_type(pg_config):
    _exec(
        pg_config,
        "CREATE TABLE seen (n bigint, amount numeric, day date, at timestamptz, ok boolean, note text, none bigint)",
    )
    values = {
        "params.n": Value(ParameterType.INTEGER, "42"),
        "params.amount": Value(ParameterType.NUMBER, "12.5000000001"),
        "params.day": Value(ParameterType.DATE, "2026-11-30"),
        "run.started_at": Value(ParameterType.TIMESTAMP, "2026-12-02T21:33:57+00:00"),
        "params.ok": Value(ParameterType.BOOLEAN, "true"),
        'steps["Load orders"].watermark_after': Value(ParameterType.TEXT, "it's 100% text; DROP TABLE seen; --"),
        "params.none": Value(ParameterType.INTEGER, None),
    }
    dest = _sql_dest(pg_config)
    try:
        rows = dest.run_sql(
            "INSERT INTO seen VALUES ({{ params.n }}, {{params.amount}}, {{ params.day }}, {{ run.started_at }}, "
            '{{ params.ok }}, {{ steps["Load orders"].watermark_after }}, {{ params.none }}); '
            "INSERT INTO seen (n) SELECT {{ params.n }} + 100 % 7",
            values,
        )
    finally:
        dest.close()
    assert rows == 1
    assert _rows(pg_config, "SELECT n, amount, day::text, ok, note, none FROM seen WHERE note IS NOT NULL") == [
        (42, Decimal("12.5000000001"), "2026-11-30", True, "it's 100% text; DROP TABLE seen; --", None)
    ]
    assert _rows(pg_config, "SELECT at = '2026-12-02T21:33:57Z'::timestamptz FROM seen WHERE note IS NOT NULL") == [
        (True,)
    ]
    assert _rows(pg_config, "SELECT n FROM seen WHERE note IS NULL") == [(44,)]


def test_a_parameter_inside_a_quoted_string_is_that_strings_characters_never_sql(pg_config):
    # The mistake a step's author can make: quotes around a parameter. Whatever the value holds,
    # the text the server gets is the same, so the value can end no string and start no statement.
    _exec(pg_config, "CREATE TABLE seen (note text)")
    hostile = Value(ParameterType.TEXT, "'); DROP TABLE seen; --")
    dest = _sql_dest(pg_config)
    try:
        dest.run_sql("INSERT INTO seen VALUES ('{{ params.note }}')", {"params.note": hostile})
        dest.run_sql("INSERT INTO seen VALUES ({{ params.note }})", {"params.note": hostile})
    finally:
        dest.close()
    assert _rows(pg_config, "SELECT note FROM seen ORDER BY 1") == [
        ("'); DROP TABLE seen; --",),
        ("(current_setting($fm$ferryman.p0$fm$)::text)",),
    ]


def test_run_sql_refuses_a_parameter_it_was_given_no_value_for(pg_config):
    _exec(pg_config, "CREATE TABLE seen (n int)")
    dest = _sql_dest(pg_config)
    try:
        with pytest.raises(PipelineConfigError, match="params.n"):
            dest.run_sql("INSERT INTO seen VALUES ({{ params.n }})")
        # Braces that name no parameter are the text's own.
        dest.run_sql("INSERT INTO seen SELECT length('{{ not one }}')")
    finally:
        dest.close()
    assert _rows(pg_config, "SELECT n FROM seen") == [(13,)]


def test_run_sql_that_fails_part_way_leaves_nothing_and_says_why_in_the_servers_words(pg_config):
    _exec(pg_config, "CREATE TABLE orders (id int PRIMARY KEY)")
    dest = _sql_dest(pg_config)
    try:
        with pytest.raises(PipelineConfigError) as refused:
            dest.run_sql("INSERT INTO orders VALUES (1); INSERT INTO orders VALUES (1)")
        assert str(refused.value).splitlines() == [
            'duplicate key value violates unique constraint "orders_pkey" (SQLSTATE 23505)',
            "Detail: Key (id)=(1) already exists.",
        ]
        with pytest.raises(PipelineConfigError, match=r'relation "nowhere" does not exist \(SQLSTATE 42P01\)'):
            dest.run_sql("SELECT * FROM nowhere")
        # The connection is usable after each refusal.
        assert dest.run_sql("INSERT INTO orders VALUES (2)") == 1
    finally:
        dest.close()
    assert _rows(pg_config, "SELECT id FROM orders") == [(2,)]


def test_run_sql_stopped_by_a_cancel_is_a_failure_not_a_configuration_error(pg_config):
    import threading

    dest = _sql_dest(pg_config)
    threading.Timer(0.5, dest.cancel).start()
    try:
        with pytest.raises(psycopg2.OperationalError):
            dest.run_sql("CREATE TABLE half AS SELECT 1 AS x; SELECT pg_sleep(30)")
    finally:
        dest.close()
    assert _rows(pg_config, "SELECT to_regclass('half')") == [(None,)]


def test_run_sql_is_refused_on_the_control_planes_own_server(pg_config, monkeypatch):
    from ferryman.connectors.endpoints import Endpoint

    monkeypatch.setattr(
        "ferryman.connectors.destinations.postgres.check_server",
        lambda conn, endpoint, destination: Endpoint(endpoint.address, control_plane=True),
    )
    dest = _sql_dest({**pg_config, "schema": "elsewhere"})
    try:
        with pytest.raises(PipelineConfigError, match="can't run on the server that holds Ferryman's own tables"):
            dest.run_sql("SELECT 1")
    finally:
        dest.close()


def test_a_first_load_inserts_plainly_and_counts_every_row(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice"), _rec(2, "Bob"), _rec(1, "Alicia")])
    sent = []
    real = dest._upsert_counted
    dest._upsert_counted = lambda cur, upsert: sent.append(upsert) or real(cur, upsert)
    try:
        result = dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()

    # One row a key, the last one staged, with no upsert sent: the table had no rows.
    assert sent == []
    assert (result.records_written, result.records_skipped) == (2, 1)
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {1: "Alicia", 2: "Bob"}


def test_a_replace_inserts_plainly_into_the_table_it_emptied(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice")])
    dest.merge_to_final(STAGING, "users", PK, WriteMode.REPLACE, DeleteStrategy.IGNORE)
    dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    dest.write_staging(STAGING, iter([_rec(2, "Bob"), _rec(3, "Cara")]))
    sent = []
    real = dest._upsert_counted
    dest._upsert_counted = lambda cur, upsert: sent.append(upsert) or real(cur, upsert)
    try:
        result = dest.merge_to_final(STAGING, "users", PK, WriteMode.REPLACE, DeleteStrategy.IGNORE)
    finally:
        dest.close()

    assert sent == []
    assert (result.records_inserted, result.records_deleted) == (2, 1)
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {2: "Bob", 3: "Cara"}


def test_a_first_load_still_fires_a_statement_trigger_on_update(pg_config):
    # The upsert fires a statement-level UPDATE trigger even when it updates no row, and a
    # plain INSERT never would: a table with one is loaded by the upsert, as it always was.
    dest = _prepared_dest(pg_config, [_rec(1, "Alice")])
    _exec(
        pg_config,
        "CREATE TABLE fired (at timestamptz)",
        "CREATE FUNCTION note_update() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN INSERT INTO fired VALUES (now()); RETURN NULL; END $$",
        "CREATE TRIGGER noted AFTER UPDATE ON users FOR EACH STATEMENT EXECUTE FUNCTION note_update()",
    )
    try:
        result = dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()

    assert result.records_inserted == 1
    assert _rows(pg_config, "SELECT count(*) FROM fired") == [(1,)]


def test_a_disabled_or_row_level_update_trigger_leaves_a_first_load_a_plain_insert(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice")])
    _exec(
        pg_config,
        "CREATE FUNCTION nothing() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END $$",
        "CREATE TRIGGER by_row BEFORE UPDATE ON users FOR EACH ROW EXECUTE FUNCTION nothing()",
        "CREATE TRIGGER off AFTER UPDATE ON users FOR EACH STATEMENT EXECUTE FUNCTION nothing()",
        "ALTER TABLE users DISABLE TRIGGER off",
    )
    sent = []
    real = dest._upsert_counted
    dest._upsert_counted = lambda cur, upsert: sent.append(upsert) or real(cur, upsert)
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()

    assert sent == []
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {1: "Alice"}


def test_a_change_read_s_first_snapshot_inserts_plainly_and_counts_every_row(pg_config):
    dest = _prepared_dest(
        pg_config,
        [
            _rec(1, "Alice", operation=Operation.INSERT),
            _rec(2, "Bob", operation=Operation.INSERT),
            _rec(1, "Alicia", operation=Operation.UPDATE),
            _rec(3, "Cara", operation=Operation.INSERT),
            _rec(3, None, operation=Operation.DELETE),
        ],
    )
    sent = []
    real = dest._upsert_counted
    dest._upsert_counted = lambda cur, upsert: sent.append(upsert) or real(cur, upsert)
    try:
        result = dest.apply_changes(STAGING, "users", PK, DeleteStrategy.HARD_DELETE, full_snapshot=True)
    finally:
        dest.close()

    # One row a key, its last change, and none for the key whose last change was a delete,
    # with no upsert sent: the table had no rows.
    assert sent == []
    assert (result.records_inserted, result.records_updated) == (2, 0)
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {1: "Alicia", 2: "Bob"}


def test_changes_onto_rows_are_still_an_upsert(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice", operation=Operation.INSERT)])
    dest.apply_changes(STAGING, "users", PK, DeleteStrategy.HARD_DELETE, full_snapshot=True)
    dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    dest.write_staging(
        STAGING, iter([_rec(1, "Alicia", operation=Operation.UPDATE), _rec(2, "Bob", operation=Operation.INSERT)])
    )
    sent = []
    real = dest._upsert_counted
    dest._upsert_counted = lambda cur, upsert: sent.append(upsert) or real(cur, upsert)
    try:
        result = dest.apply_changes(STAGING, "users", PK, DeleteStrategy.HARD_DELETE)
    finally:
        dest.close()

    assert len(sent) == 1
    assert (result.records_inserted, result.records_updated) == (1, 1)
    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {1: "Alicia", 2: "Bob"}


def test_a_row_another_writer_adds_to_an_empty_table_sends_a_snapshot_to_the_upsert(pg_config):
    dest = _prepared_dest(
        pg_config, [_rec(1, "Alice", operation=Operation.INSERT), _rec(2, "Bob", operation=Operation.INSERT)]
    )
    real = dest._insert_into_empty

    def with_theirs(cur, insert, upsert):
        _exec(pg_config, "INSERT INTO users (id, name) VALUES (1, 'theirs')")
        return real(cur, insert, upsert)

    dest._insert_into_empty = with_theirs
    try:
        result = dest.apply_changes(STAGING, "users", PK, DeleteStrategy.IGNORE, full_snapshot=True)
    finally:
        dest.close()

    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {1: "Alice", 2: "Bob"}
    assert (result.records_inserted, result.records_updated) == (1, 1)


@pytest.mark.parametrize("mode, landed", [(WriteMode.MERGE, "Alice"), (WriteMode.APPEND, "theirs")])
def test_a_row_another_writer_adds_to_an_empty_table_sends_the_load_to_the_upsert(pg_config, mode, landed):
    # The table read empty, and a row for a staged key is there by the time the insert reaches
    # it: the key's index refuses the plain insert, and the upsert decides as it always did.
    dest = _prepared_dest(pg_config, [_rec(1, "Alice"), _rec(2, "Bob")])
    real = dest._insert_into_empty

    def with_theirs(cur, insert, upsert):
        _exec(pg_config, "INSERT INTO users (id, name) VALUES (1, 'theirs')")
        return real(cur, insert, upsert)

    dest._insert_into_empty = with_theirs
    try:
        result = dest.merge_to_final(STAGING, "users", PK, mode, DeleteStrategy.IGNORE)
    finally:
        dest.close()

    assert dict(_rows(pg_config, "SELECT id, name FROM users")) == {1: landed, 2: "Bob"}
    assert result.records_written == (2 if mode == WriteMode.MERGE else 1)


def _told(act) -> tuple[BaseException, str]:
    # What a run would store of its failure.
    try:
        act()
    except Exception as exc:
        return exc, traceback.format_exc()
    raise AssertionError("nothing was refused")


def test_a_row_without_a_key_is_refused_without_its_values(pg_config):
    # The table's own primary key refused it in words that hold the whole row. The row is named
    # first: a traceback prints the line that called.
    row = {"id": None, "region": "eu", "name": "private-name"}
    exc, told = _told(lambda: _key_merge(pg_config, ["id"], [row], not_null={"id"}))
    assert isinstance(exc, PipelineConfigError)
    assert "A row has no value in id, part of the pipeline's key" in told
    assert "private-name" not in told


@pytest.mark.parametrize(
    "constraint, names",
    [
        ("ADD CONSTRAINT only_eu CHECK (region = 'eu')", "only_eu"),
        ("ADD CONSTRAINT one_region UNIQUE (region)", "one_region"),
    ],
)
def test_a_constraint_s_refusal_is_told_without_the_row_s_values(pg_config, constraint, names):
    _key_merge(pg_config, ["id"], [{"id": 1, "region": "eu", "name": "a"}], not_null={"id"})
    _exec(pg_config, f"ALTER TABLE users {constraint}")
    bad = {"id": 2, "region": "private-region", "name": "b"}
    if names == "one_region":
        _exec(pg_config, "INSERT INTO users (id, region, name) VALUES (9, 'private-region', 'z')")
    exc, told = _told(lambda: _key_merge(pg_config, ["id"], [bad], not_null={"id"}))
    assert not isinstance(exc, PipelineConfigError)
    assert "The destination refused a row" in told and names in told
    assert "private-region" not in told


def test_duplicate_keys_are_told_without_the_key(pg_config):
    _exec(
        pg_config,
        "CREATE TABLE users (id int, region text, name text)",
        "INSERT INTO users VALUES (1, 'private-key', 'a'), (2, 'private-key', 'b')",
    )
    exc, told = _told(lambda: _prepare(pg_config, "users", ["region"]))
    assert isinstance(exc, PipelineConfigError)
    assert "duplicate primary keys" in told and "private-key" not in told


@pytest.mark.parametrize(
    "act",
    [
        "RAISE EXCEPTION 'bad region %', NEW.region USING ERRCODE = '23514'",
        "RAISE EXCEPTION 'bad region %', NEW.region",
        "RAISE EXCEPTION 'bad region %', NEW.region USING ERRCODE = '42501'",
        "RAISE EXCEPTION 'no' USING ERRCODE = '23514', CONSTRAINT = NEW.region",
        "RAISE EXCEPTION 'no' USING ERRCODE = '23502', COLUMN = NEW.region",
        "NEW.id := NEW.region::int",
    ],
)
def test_a_trigger_s_refusal_is_told_without_its_words(pg_config, act):
    # A trigger can put a row's value in any part of its error, under any SQLSTATE.
    _key_merge(pg_config, ["id"], [{"id": 1, "region": "eu", "name": "a"}], not_null={"id"})
    _exec(
        pg_config,
        f"CREATE FUNCTION refuse() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN {act}; RETURN NEW; END $$",
        "CREATE TRIGGER refuse BEFORE INSERT ON users FOR EACH ROW EXECUTE FUNCTION refuse()",
    )
    bad = {"id": 2, "region": "private-region", "name": "b"}
    _, told = _told(lambda: _key_merge(pg_config, ["id"], [bad], not_null={"id"}))
    assert "The destination refused a row: a constraint, a trigger or a column's type" in told
    assert "private-region" not in told


@pytest.mark.parametrize("lost", [psycopg2.OperationalError("connection lost"), KeyboardInterrupt()])
def test_a_refusal_whose_name_can_t_be_looked_up_is_told_without_the_row_s_values(pg_config, monkeypatch, lost):
    _key_merge(pg_config, ["id"], [{"id": 1, "region": "eu", "name": "a"}], not_null={"id"})
    _exec(pg_config, "ALTER TABLE users ADD CONSTRAINT only_eu CHECK (region = 'eu')")

    class Lost:
        closed = 0

        def rollback(self):
            raise lost

    looked_up = PostgresDestination._refused_by

    def lose(self, exc, stream):
        held, self._conn = self._conn, Lost()
        try:
            return looked_up(self, exc, stream)
        finally:
            self._conn = held

    monkeypatch.setattr(PostgresDestination, "_refused_by", lose)
    bad = {"id": 2, "region": "private-region", "name": "b"}
    with pytest.raises(BaseException) as caught:
        _key_merge(pg_config, ["id"], [bad], not_null={"id"})
    told = "".join(traceback.format_exception(caught.value))
    assert type(caught.value) is (RuntimeError if isinstance(lost, psycopg2.Error) else KeyboardInterrupt)
    assert "private-region" not in told


def test_a_first_load_that_loses_its_connection_is_told_without_the_row_s_values(pg_config, monkeypatch):
    # The plain insert was refused, in words that hold the value, and the upsert after it failed.
    _key_merge(pg_config, ["id"], [], not_null={"id"})
    _exec(pg_config, "CREATE UNIQUE INDEX one_region ON users (region)")

    def lose(self, cur, upsert):
        raise psycopg2.OperationalError("connection lost")

    monkeypatch.setattr(PostgresDestination, "_upsert_counted", lose)
    rows = [{"id": n, "region": "private-region", "name": "a"} for n in (1, 2)]
    exc, told = _told(lambda: _key_merge(pg_config, ["id"], rows, not_null={"id"}))
    assert isinstance(exc, psycopg2.OperationalError)
    assert "private-region" not in told


def test_a_copy_that_loses_its_connection_is_told_without_the_value(pg_config, monkeypatch):
    def lose(self, staging_table, column):
        raise psycopg2.OperationalError("connection lost")

    monkeypatch.setattr(PostgresDestination, "_column_type", lose)
    row = {"id": "private-id", "region": "eu", "name": "a"}
    exc, told = _told(lambda: _key_merge(pg_config, ["id"], [row], not_null={"id"}))
    assert isinstance(exc, psycopg2.OperationalError)
    assert "private-id" not in told


def test_a_partitioned_table_keyed_by_a_column_named_held_is_counted(pg_config):
    _exec(
        pg_config,
        "CREATE TABLE public.users (held int, name text, _extracted_at timestamptz NOT NULL DEFAULT now(), "
        "PRIMARY KEY (held)) PARTITION BY RANGE (held)",
        "CREATE TABLE public.users_all PARTITION OF public.users FOR VALUES FROM (0) TO (100)",
    )
    schema = SourceSchema(stream="users", columns={"held": "integer", "name": "text"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        for rows, counts in (([(1, "a")], (1, 0)), ([(1, "b"), (2, "c")], (1, 1))):
            dest.prepare_staging_table(STAGING, "users", schema, ["held"])
            records = [dataclasses.replace(_rec(0, ""), data={"held": k, "name": v}) for k, v in rows]
            dest.write_staging(STAGING, records)
            result = dest.merge_to_final(STAGING, "users", ["held"], WriteMode.MERGE, DeleteStrategy.IGNORE)
            assert (result.records_inserted, result.records_updated) == counts
    finally:
        dest.close()


def test_a_partitioned_table_is_merged_and_changed_and_its_rows_are_counted(pg_config):
    _exec(
        pg_config,
        "CREATE TABLE public.users (id int, name text, _extracted_at timestamptz NOT NULL DEFAULT now(), "
        "_deleted_at timestamptz, PRIMARY KEY (id)) PARTITION BY RANGE (id)",
        "CREATE TABLE public.users_low PARTITION OF public.users FOR VALUES FROM (0) TO (10)",
        "CREATE TABLE public.users_high PARTITION OF public.users FOR VALUES FROM (10) TO (100)",
    )
    for records, counts in (
        ([_rec(1, "a"), _rec(11, "b")], (2, 0)),
        ([_rec(1, "a2"), _rec(11, "b"), _rec(12, "c")], (1, 1)),
    ):
        dest = _prepared_dest(pg_config, records)
        try:
            result = dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
        finally:
            dest.close()
        assert (result.records_inserted, result.records_updated) == counts
    dest = _prepared_dest(
        pg_config, [_rec(2, "d", operation=Operation.INSERT), _rec(12, "c2", operation=Operation.UPDATE)]
    )
    try:
        result = dest.apply_changes(STAGING, "users", PK, DeleteStrategy.HARD_DELETE)
    finally:
        dest.close()
    assert (result.records_inserted, result.records_updated) == (1, 1)
    assert _rows(pg_config, "SELECT id, name FROM users ORDER BY id") == [(1, "a2"), (2, "d"), (11, "b"), (12, "c2")]


def test_a_widened_column_a_view_reads_is_a_configuration_error(pg_config):
    _prepared_dest(pg_config, []).close()
    _exec(pg_config, "CREATE VIEW names AS SELECT id FROM users")
    wider = SourceSchema(stream="users", columns={**SCHEMA.columns, "id": "bigint"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        with pytest.raises(PipelineConfigError, match="a view uses the column"):
            dest.prepare_staging_table(STAGING, "users", wider, PK)
    finally:
        dest.close()


def test_a_widened_partition_key_is_a_configuration_error(pg_config):
    _exec(
        pg_config,
        "CREATE TABLE public.users (id int, name text, _extracted_at timestamptz NOT NULL DEFAULT now(), "
        "_deleted_at timestamptz, PRIMARY KEY (id)) PARTITION BY RANGE (id)",
    )
    wider = SourceSchema(stream="users", columns={**SCHEMA.columns, "id": "bigint"})
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        with pytest.raises(PipelineConfigError, match="the database refused to change the column"):
            dest.prepare_staging_table(STAGING, "users", wider, PK)
    finally:
        dest.close()


@pytest.mark.parametrize("always", ["ALWAYS", "BY DEFAULT"])
def test_an_identity_key_takes_the_sources_values(pg_config, always):
    _exec(
        pg_config,
        f"CREATE TABLE public.users (id int GENERATED {always} AS IDENTITY PRIMARY KEY, name text, "
        "_extracted_at timestamptz NOT NULL DEFAULT now(), _deleted_at timestamptz)",
    )
    for records in ([_rec(7, "a")], [_rec(7, "a2"), _rec(9, "b")]):
        dest = _prepared_dest(pg_config, records)
        try:
            dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
        finally:
            dest.close()
    dest = _prepared_dest(pg_config, [_rec(11, "c", operation=Operation.INSERT)])
    try:
        dest.apply_changes(STAGING, "users", PK, DeleteStrategy.HARD_DELETE)
    finally:
        dest.close()
    assert _rows(pg_config, "SELECT id, name FROM users ORDER BY id") == [(7, "a2"), (9, "b"), (11, "c")]


@pytest.mark.parametrize("made", ["int GENERATED ALWAYS AS IDENTITY", "int GENERATED ALWAYS AS (id * 2) STORED"])
def test_a_column_only_the_database_writes_is_refused_when_copied(pg_config, made):
    _exec(
        pg_config,
        f"CREATE TABLE public.users (id int PRIMARY KEY, name text, n {made}, "
        "_extracted_at timestamptz NOT NULL DEFAULT now(), _deleted_at timestamptz)",
    )
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        copied = SourceSchema(stream="users", columns={**SCHEMA.columns, "n": "integer"})
        with pytest.raises(PipelineConfigError, match="n is generated by the database"):
            dest.prepare_staging_table(STAGING, "users", copied, PK)
    finally:
        dest.close()


def test_a_database_in_another_encoding_takes_what_it_can_store(pg_config):
    _exec(
        pg_config,
        "DROP DATABASE IF EXISTS latin",
        "CREATE DATABASE latin ENCODING 'LATIN1' LC_COLLATE 'C' LC_CTYPE 'C' TEMPLATE template0",
    )
    latin = {**pg_config, "dbname": "latin"}
    dest = _prepared_dest(latin, [_rec(1, "café")])
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
        assert _rows(latin, "SELECT name FROM users") == [("café",)]
        with pytest.raises(PipelineConfigError) as refused:
            dest.write_staging(STAGING, iter([_rec(2, "λόγος")]))
        assert "λ" not in str(refused.value)
    finally:
        dest.close()
    _exec(pg_config, "DROP DATABASE latin WITH (FORCE)")


def test_bytes_inside_a_json_value_are_stored_as_hex(pg_config):
    schema = SourceSchema(stream="users", columns={"id": "integer", "doc": "jsonb"})
    record = Record(
        stream="users", data={"id": 1, "doc": {"parts": [b"\xde\xad", None]}}, extracted_at=datetime.now(timezone.utc)
    )
    dest = _prepared_dest(pg_config, [record], schema=schema)
    try:
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert _rows(pg_config, "SELECT doc FROM users") == [({"parts": ["\\xdead", None]},)]
