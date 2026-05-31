from datetime import datetime, timezone

import psycopg2
import pytest

from dataroute.connectors.base import SourceSchema
from dataroute.connectors.destinations.postgres import PostgresDestination
from dataroute.enums import DeleteStrategy, Operation, WriteMode
from dataroute.records import Record

SCHEMA = SourceSchema(stream="users", columns={"id": "integer", "name": "text"})
STAGING = "_dr_staging_testpipeline"


def _rec(rid, name, key, content_hash):
    return Record(
        stream="users",
        data={"id": rid, "name": name},
        extracted_at=datetime.now(timezone.utc),
        record_key=key,
        content_hash=content_hash,
    )


def _rec_op(rid, name, key, content_hash, operation):
    return Record(
        stream="users",
        data={"id": rid, "name": name},
        extracted_at=datetime.now(timezone.utc),
        record_key=key,
        content_hash=content_hash,
        operation=operation,
    )


def _rows(config, sql):
    conn = psycopg2.connect(**config)
    with conn.cursor() as cur:
        cur.execute(sql)
        rows = cur.fetchall()
    conn.close()
    return rows


def _prepared_dest(pg_config, records):
    dest = PostgresDestination()
    dest.connect(pg_config)
    dest.prepare_staging_table(STAGING, "users", SCHEMA)
    dest.write_staging(STAGING, iter(records))
    return dest


def test_destination_registered_name():
    assert PostgresDestination.name == "postgres"


def test_prepare_creates_staging_and_final(pg_config):
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA)
    finally:
        dest.close()

    staging_cols = {
        r[0] for r in _rows(
            pg_config,
            f"SELECT column_name FROM information_schema.columns "
            f"WHERE table_name = '{STAGING}'",
        )
    }
    assert {"id", "name", "_dr_record_key", "_dr_content_hash", "_dr_extracted_at"} <= staging_cols
    final_cols = {
        r[0] for r in _rows(
            pg_config,
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'users'",
        )
    }
    assert {"id", "name", "_dr_record_key", "_dr_content_hash"} <= final_cols


def test_append_writes_all(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice", "k1", "h1"), _rec(2, "Bob", "k2", "h2")])
    try:
        result = dest.merge_to_final(STAGING, "users", ["id"], WriteMode.APPEND, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert result.records_written == 2
    assert _rows(pg_config, "SELECT count(*) FROM users")[0][0] == 2


def test_replace_overwrites(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice", "k1", "h1")])
    dest.merge_to_final(STAGING, "users", ["id"], WriteMode.REPLACE, DeleteStrategy.IGNORE)
    # Second run: prepare gives fresh staging, then load different rows.
    dest.prepare_staging_table(STAGING, "users", SCHEMA)
    dest.write_staging(STAGING, iter([_rec(2, "Bob", "k2", "h2")]))
    try:
        dest.merge_to_final(STAGING, "users", ["id"], WriteMode.REPLACE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    names = {r[0] for r in _rows(pg_config, "SELECT name FROM users")}
    assert names == {"Bob"}


def test_merge_upserts_and_counts(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice", "k1", "h1"), _rec(2, "Bob", "k2", "h2")])
    r1 = dest.merge_to_final(STAGING, "users", ["id"], WriteMode.MERGE, DeleteStrategy.IGNORE)
    assert r1.records_written == 2

    # Second run: fresh staging. k1 changes (new hash), k2 unchanged, k3 new.
    dest.prepare_staging_table(STAGING, "users", SCHEMA)
    dest.write_staging(STAGING, iter([
        _rec(1, "Alicia", "k1", "h1b"),
        _rec(2, "Bob", "k2", "h2"),
        _rec(3, "Cara", "k3", "h3"),
    ]))
    try:
        r2 = dest.merge_to_final(STAGING, "users", ["id"], WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert r2.records_written == 2  # k1 updated + k3 inserted
    assert r2.records_skipped == 1  # k2 unchanged
    by_key = dict(_rows(pg_config, "SELECT _dr_record_key, name FROM users"))
    assert by_key == {"k1": "Alicia", "k2": "Bob", "k3": "Cara"}


def test_hard_delete_removes_absent_keys(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice", "k1", "h1"), _rec(2, "Bob", "k2", "h2")])
    dest.merge_to_final(STAGING, "users", ["id"], WriteMode.MERGE, DeleteStrategy.IGNORE)
    # Second run: fresh staging with only k1 present.
    dest.prepare_staging_table(STAGING, "users", SCHEMA)
    dest.write_staging(STAGING, iter([_rec(1, "Alice", "k1", "h1")]))
    try:
        dest.merge_to_final(STAGING, "users", ["id"], WriteMode.MERGE, DeleteStrategy.HARD_DELETE)
    finally:
        dest.close()
    keys = {r[0] for r in _rows(pg_config, "SELECT _dr_record_key FROM users")}
    assert keys == {"k1"}


def test_soft_delete_not_implemented(pg_config):
    dest = _prepared_dest(pg_config, [_rec(1, "Alice", "k1", "h1")])
    try:
        with pytest.raises(NotImplementedError):
            dest.merge_to_final(STAGING, "users", ["id"], WriteMode.MERGE, DeleteStrategy.SOFT_DELETE)
    finally:
        dest.close()


def test_staging_has_operation_and_seq_final_does_not(pg_config):
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA)
    finally:
        dest.close()
    staging_cols = {r[0] for r in _rows(
        pg_config,
        f"SELECT column_name FROM information_schema.columns WHERE table_name = '{STAGING}'",
    )}
    final_cols = {r[0] for r in _rows(
        pg_config,
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'users'",
    )}
    assert {"_dr_operation", "_dr_seq"} <= staging_cols
    assert "_dr_operation" not in final_cols
    assert "_dr_seq" not in final_cols


def test_apply_changes_upserts_and_deletes(pg_config):
    dest = _prepared_dest(pg_config, [
        _rec_op(1, "Alice", "k1", "h1", Operation.INSERT),
        _rec_op(2, "Bob", "k2", "h2", Operation.INSERT),
        _rec_op(1, "Alicia", "k1", "h1b", Operation.UPDATE),
        _rec_op(2, "Bob", "k2", "h2", Operation.DELETE),
    ])
    try:
        dest.apply_changes(STAGING, "users", ["id"], DeleteStrategy.HARD_DELETE)
    finally:
        dest.close()
    rows = dict(_rows(pg_config, "SELECT _dr_record_key, name FROM users"))
    assert rows == {"k1": "Alicia"}


def test_apply_changes_collapses_delete_then_insert(pg_config):
    dest = _prepared_dest(pg_config, [
        _rec_op(1, "Old", "k1", "h0", Operation.DELETE),
        _rec_op(1, "New", "k1", "h1", Operation.INSERT),
    ])
    try:
        dest.apply_changes(STAGING, "users", ["id"], DeleteStrategy.HARD_DELETE)
    finally:
        dest.close()
    rows = dict(_rows(pg_config, "SELECT _dr_record_key, name FROM users"))
    assert rows == {"k1": "New"}


def test_apply_changes_ignore_skips_deletes(pg_config):
    dest = _prepared_dest(pg_config, [
        _rec_op(1, "Alice", "k1", "h1", Operation.INSERT),
        _rec_op(1, "Alice", "k1", "h1", Operation.DELETE),
    ])
    try:
        dest.apply_changes(STAGING, "users", ["id"], DeleteStrategy.IGNORE)
    finally:
        dest.close()
    rows = dict(_rows(pg_config, "SELECT _dr_record_key, name FROM users"))
    assert rows == {"k1": "Alice"}


def test_apply_changes_soft_delete_not_implemented(pg_config):
    dest = _prepared_dest(pg_config, [_rec_op(1, "Alice", "k1", "h1", Operation.INSERT)])
    try:
        with pytest.raises(NotImplementedError):
            dest.apply_changes(STAGING, "users", ["id"], DeleteStrategy.SOFT_DELETE)
    finally:
        dest.close()


def test_cleanup_stale_staging_tables(pg_config):
    dest = PostgresDestination()
    dest.connect(pg_config)
    try:
        dest.prepare_staging_table("_dr_staging_aaaa", "users", SCHEMA)
        dest.prepare_staging_table("_dr_staging_bbbb", "users", SCHEMA)
        # 'aaaa' active (dashes stripped form), 'bbbb' not.
        dropped = dest.cleanup_stale_staging_tables(["aa-aa"])
    finally:
        dest.close()
    assert dropped == 1
    remaining = {
        r[0] for r in _rows(
            pg_config,
            "SELECT table_name FROM information_schema.tables WHERE table_name LIKE '\\_dr\\_staging%'",
        )
    }
    assert remaining == {"_dr_staging_aaaa"}
