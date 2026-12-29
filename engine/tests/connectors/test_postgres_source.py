import json
import re

import psycopg2
import pytest

from ferryman.connectors.sources.postgres import PostgresSource
from ferryman.enums import ReadStrategy
from tests.reads import read_of


def _exec(config, sql):
    conn = psycopg2.connect(**config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(sql)
    conn.close()


def test_source_registered_name():
    assert PostgresSource.name == "postgres"


def test_discover_returns_columns(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, name text, active boolean)")
    src = PostgresSource()
    src.connect(pg_config)
    try:
        schema = src.discover("users")
    finally:
        src.close()

    assert schema.stream == "users"
    assert set(schema.columns) == {"id", "name", "active"}
    assert schema.columns["id"] == "integer"
    assert schema.columns["active"] == "boolean"


def test_discover_treats_a_dot_as_part_of_the_table_name(pg_config):
    # A stream is a bare table name in the connection's schema (H-10); "public.orders" is
    # not a qualifier, so it names no table here.
    _exec(pg_config, "CREATE TABLE public.orders (id int PRIMARY KEY, total numeric)")
    src = PostgresSource()
    src.connect(pg_config)
    try:
        assert src.discover("public.orders").columns == {}
        assert set(src.discover("orders").columns) == {"id", "total"}
    finally:
        src.close()


def test_extract_yields_all_rows(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, name text)")
    _exec(pg_config, "INSERT INTO users VALUES (1, 'Alice'), (2, 'Bob')")
    src = PostgresSource()
    src.connect(pg_config)
    try:
        rows = list(src.extract("users", None))
    finally:
        src.close()

    assert len(rows) == 2
    by_id = {r.data["id"]: r.data["name"] for r in rows}
    assert by_id == {1: "Alice", 2: "Bob"}
    assert all(r.stream == "users" for r in rows)
    assert all(r.extracted_at is not None for r in rows)


def test_source_supports_incremental():
    assert ReadStrategy.INCREMENTAL in PostgresSource.supported_strategies


def _extract_vs(pg_config, state):
    src = PostgresSource()
    src.connect(pg_config)
    try:
        rows = list(src.extract("events", read_of(state)))
    finally:
        src.close()
    return sorted(r.data["v"] for r in rows)


def test_extract_incremental_inclusive(pg_config):
    _exec(pg_config, "CREATE TABLE events (id int PRIMARY KEY, v int)")
    _exec(pg_config, "INSERT INTO events VALUES (1, 10), (2, 20), (3, 30)")
    state = {"cursor_column": "v", "cursor_value": 20, "inclusive": True}
    assert _extract_vs(pg_config, state) == [20, 30]


def test_extract_incremental_exclusive(pg_config):
    _exec(pg_config, "CREATE TABLE events (id int PRIMARY KEY, v int)")
    _exec(pg_config, "INSERT INTO events VALUES (1, 10), (2, 20), (3, 30)")
    state = {"cursor_column": "v", "cursor_value": 20, "inclusive": False}
    assert _extract_vs(pg_config, state) == [30]


def test_extract_incremental_no_value_returns_all(pg_config):
    _exec(pg_config, "CREATE TABLE events (id int PRIMARY KEY, v int)")
    _exec(pg_config, "INSERT INTO events VALUES (1, 10), (2, 20), (3, 30)")
    state = {"cursor_column": "v", "cursor_value": None, "inclusive": True}
    assert _extract_vs(pg_config, state) == [10, 20, 30]


def test_extract_incremental_timestamp_cursor(pg_config):
    _exec(pg_config, "CREATE TABLE events (id int PRIMARY KEY, v int, updated_at timestamptz)")
    _exec(
        pg_config,
        "INSERT INTO events VALUES "
        "(1, 10, '2026-01-01T00:00:00+00'), "
        "(2, 20, '2026-01-02T00:00:00+00'), "
        "(3, 30, '2026-01-03T00:00:00+00')",
    )
    state = {"cursor_column": "updated_at", "cursor_value": "2026-01-02T00:00:00+00:00", "inclusive": False}
    assert _extract_vs(pg_config, state) == [30]


def _has_uk(pg_config, stream, cols):
    src = PostgresSource()
    src.connect(pg_config)
    try:
        return src.has_unique_key(stream, cols)
    finally:
        src.close()


def test_has_unique_key_primary_key(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, name text)")
    assert _has_uk(pg_config, "users", ["id"]) is True


def test_has_unique_key_composite_pk(pg_config):
    _exec(pg_config, "CREATE TABLE events (a int, b int, v int, PRIMARY KEY (a, b))")
    assert _has_uk(pg_config, "events", ["a", "b"]) is True


def test_has_unique_key_unique_constraint(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int, email text UNIQUE)")
    assert _has_uk(pg_config, "users", ["email"]) is True


def test_has_unique_key_subset_covers_superset(pg_config):
    # unique on id alone proves (id, region) is unique too
    _exec(pg_config, "CREATE TABLE users (id int UNIQUE, region text)")
    assert _has_uk(pg_config, "users", ["id", "region"]) is True


def test_has_unique_key_none_when_no_key(pg_config):
    _exec(pg_config, "CREATE TABLE logs (id int, msg text)")
    assert _has_uk(pg_config, "logs", ["id"]) is False


def test_has_unique_key_ignores_partial_unique_index(pg_config):
    _exec(pg_config, "CREATE TABLE t (id int, active boolean)")
    _exec(pg_config, "CREATE UNIQUE INDEX t_partial ON t (id) WHERE active")
    assert _has_uk(pg_config, "t", ["id"]) is False


def test_has_unique_key_ignores_expression_unique_index(pg_config):
    _exec(pg_config, "CREATE TABLE t (id int, name text)")
    _exec(pg_config, "CREATE UNIQUE INDEX t_lower ON t (lower(name))")
    assert _has_uk(pg_config, "t", ["name"]) is False


def test_has_unique_key_ignores_an_invalid_unique_index(pg_config):
    # H-09: a failed CREATE UNIQUE INDEX CONCURRENTLY leaves an INVALID index over duplicate
    # rows; trusting it let DISTINCT ON silently collapse distinct rows.
    _exec(pg_config, "CREATE TABLE dup (a int, v text); INSERT INTO dup VALUES (1, 'x'), (1, 'y')")
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        with pytest.raises(psycopg2.errors.UniqueViolation):
            cur.execute("CREATE UNIQUE INDEX CONCURRENTLY dup_a ON dup (a)")
        cur.execute("SELECT indisvalid FROM pg_index WHERE indexrelid = 'dup_a'::regclass")
        assert cur.fetchone() == (False,)
    conn.close()
    assert _has_uk(pg_config, "dup", ["a"]) is False


def test_has_unique_key_view_returns_none(pg_config):
    _exec(pg_config, "CREATE TABLE base (id int PRIMARY KEY, v int)")
    _exec(pg_config, "CREATE VIEW v_users AS SELECT id, v FROM base")
    assert _has_uk(pg_config, "v_users", ["id"]) is None


def test_has_unique_key_missing_relation_returns_none(pg_config):
    assert _has_uk(pg_config, "does_not_exist", ["id"]) is None


def _keys(pg_config, stream):
    src = PostgresSource()
    src.connect(pg_config)
    try:
        return src.unique_keys(stream)
    finally:
        src.close()


def test_unique_keys_lists_each_key_in_its_own_column_order_primary_first(pg_config):
    # The wizard offers each of these as the pipeline's key (#580), so a key's columns come in
    # the key's order, not the table's, and the primary key leads whatever its index is named.
    _exec(
        pg_config,
        "CREATE TABLE orders (number int NOT NULL, region text NOT NULL, id int, code text, "
        "CONSTRAINT a_first_by_name UNIQUE (region, number), CONSTRAINT z_pk PRIMARY KEY (id), UNIQUE (code))",
    )
    assert _keys(pg_config, "orders") == [["id"], ["region", "number"], ["code"]]


def test_unique_keys_leaves_out_what_proves_nothing(pg_config):
    _exec(pg_config, "CREATE TABLE t (a int, b int, c int, d int)")
    _exec(pg_config, "CREATE UNIQUE INDEX t_partial ON t (a) WHERE b > 0")
    _exec(pg_config, "CREATE UNIQUE INDEX t_expression ON t ((c + 1))")
    _exec(pg_config, "CREATE UNIQUE INDEX t_include ON t (d) INCLUDE (a)")
    assert _keys(pg_config, "t") == [["d"]]


def test_unique_keys_is_empty_for_a_table_with_no_key_and_none_for_a_view(pg_config):
    _exec(pg_config, "CREATE TABLE base (id int, v int)")
    _exec(pg_config, "CREATE VIEW v_base AS SELECT id, v FROM base")
    assert _keys(pg_config, "base") == []
    assert _keys(pg_config, "v_base") is None
    assert _keys(pg_config, "does_not_exist") is None


def test_a_view_is_listed_discovered_and_read_like_a_table(pg_config):
    # #581: a view was pickable before anything said it could be read. Every column of a view
    # reports nullable, whatever the table under it says.
    _exec(pg_config, "CREATE TABLE events (id int PRIMARY KEY, v int NOT NULL, updated_at timestamptz NOT NULL)")
    _exec(
        pg_config,
        "INSERT INTO events VALUES (1, 10, '2026-01-01T00:00:00+00'), (2, 20, '2026-01-02T00:00:00+00'), "
        "(3, 30, '2026-01-03T00:00:00+00')",
    )
    _exec(pg_config, "CREATE VIEW late_events AS SELECT id, v * 2 AS doubled, updated_at FROM events WHERE id > 1")
    _exec(pg_config, "CREATE MATERIALIZED VIEW stored_events AS SELECT * FROM events")
    src = PostgresSource()
    src.connect(pg_config)
    try:
        streams = src.list_streams()
        assert "late_events" in streams and "stored_events" not in streams
        schema = src.discover("late_events")
        assert list(schema.columns) == ["id", "doubled", "updated_at"]
        assert schema.not_null == set()
        assert sorted(r.data["doubled"] for r in src.extract("late_events", None)) == [40, 60]
        state = {"cursor_column": "updated_at", "cursor_value": "2026-01-02T00:00:00+00:00", "inclusive": False}
        assert [r.data["id"] for r in src.extract("late_events", read_of(state))] == [3]
        # Capped, the read orders by the cursor and then the pipeline's key.
        capped = {"cursor_column": "updated_at", "cursor_value": None, "key_columns": ["id"], "row_limit": 1}
        assert [r.data["id"] for r in src.extract("late_events", read_of(capped))] == [2]
    finally:
        src.close()


def test_discover_preserves_type_fidelity(pg_config):
    _exec(pg_config, "CREATE TABLE t (id int PRIMARY KEY, name varchar(10), price numeric(10,2), tags int[])")
    src = PostgresSource()
    src.connect(pg_config)
    try:
        cols = src.discover("t").columns
    finally:
        src.close()
    assert cols["name"] == "character varying(10)"
    assert cols["price"] == "numeric(10,2)"
    assert cols["tags"] == "integer[]"


def test_discover_captures_not_null(pg_config):
    _exec(pg_config, "CREATE TABLE t (id int PRIMARY KEY, name text NOT NULL, bio text)")
    src = PostgresSource()
    src.connect(pg_config)
    try:
        schema = src.discover("t")
    finally:
        src.close()
    assert "id" in schema.not_null  # PK is implicitly NOT NULL
    assert "name" in schema.not_null
    assert "bio" not in schema.not_null


def test_list_streams_returns_tables_and_views(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY)")
    _exec(pg_config, "CREATE TABLE orders (id int PRIMARY KEY)")
    _exec(pg_config, "CREATE VIEW v_active AS SELECT id FROM users")
    src = PostgresSource()
    src.connect(pg_config)
    try:
        streams = src.list_streams()
    finally:
        src.close()
    assert streams == ["orders", "users", "v_active"]  # sorted, tables + views


def _primary_key(pg_config, stream):
    src = PostgresSource()
    src.connect(pg_config)
    try:
        return src.discover(stream).primary_key
    finally:
        src.close()


def test_discover_reports_the_primary_key_in_key_order(pg_config):
    _exec(pg_config, "CREATE TABLE pairs (a int, b int, c int, PRIMARY KEY (b, a))")
    assert _primary_key(pg_config, "pairs") == ["b", "a"]


def test_discover_reports_a_single_column_key(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, name text)")
    assert _primary_key(pg_config, "users") == ["id"]


def test_a_table_without_a_primary_key_reports_none_even_with_a_unique_index(pg_config):
    _exec(pg_config, "CREATE TABLE loose (id int, name text); CREATE UNIQUE INDEX loose_id ON loose (id)")
    assert _primary_key(pg_config, "loose") == []


def test_included_columns_are_not_part_of_the_key(pg_config):
    _exec(pg_config, "CREATE TABLE inc (a int, b int, PRIMARY KEY (a) INCLUDE (b))")
    assert _primary_key(pg_config, "inc") == ["a"]


def test_a_view_has_no_primary_key(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY); CREATE VIEW v_users AS SELECT id FROM users")
    assert _primary_key(pg_config, "v_users") == []


def test_the_key_is_read_from_the_schema_the_source_is_set_to(pg_config):
    _exec(
        pg_config,
        "CREATE SCHEMA sales; CREATE SCHEMA other; "
        "CREATE TABLE sales.t (id int PRIMARY KEY, x int); "
        "CREATE TABLE other.t (x int PRIMARY KEY, id int)",
    )
    src = PostgresSource()
    src.connect({**pg_config, "schema": "sales"})
    try:
        assert src.discover("t").primary_key == ["id"]
    finally:
        src.close()


def test_the_namespace_is_the_schema():
    assert PostgresSource.namespace_key == "schema"
    assert PostgresSource.namespace_label == "Schema"
    assert PostgresSource.default_namespace == "public"


def test_list_namespaces_returns_user_schemas_and_no_system_ones(pg_config):
    _exec(pg_config, "CREATE SCHEMA sales")
    _exec(pg_config, "CREATE SCHEMA archive")
    src = PostgresSource()
    src.connect(pg_config)
    try:
        namespaces = src.list_namespaces()
    finally:
        src.close()
    assert namespaces == ["archive", "public", "sales"]


def test_list_namespaces_leaves_out_a_schema_the_user_cannot_use(pg_config):
    _exec(pg_config, "CREATE SCHEMA sales")
    _exec(pg_config, "CREATE SCHEMA hidden")
    _exec(pg_config, "CREATE ROLE reader LOGIN PASSWORD 'r'")
    _exec(pg_config, "GRANT USAGE ON SCHEMA sales TO reader")
    _exec(pg_config, f"GRANT CONNECT ON DATABASE {pg_config['dbname']} TO reader")
    src = PostgresSource()
    src.connect({**pg_config, "user": "reader", "password": "r"})
    try:
        namespaces = src.list_namespaces()
    finally:
        src.close()
        _exec(pg_config, "DROP OWNED BY reader")
        _exec(pg_config, "DROP ROLE reader")
    assert "sales" in namespaces and "hidden" not in namespaces


def _identity(pg_config, stream):
    src = PostgresSource()
    src.connect(pg_config)
    try:
        return src.replica_identity_columns(stream)
    finally:
        src.close()


def test_replica_identity_default_is_the_primary_key(pg_config):
    _exec(pg_config, "CREATE TABLE u (id int, email text UNIQUE, PRIMARY KEY (id))")
    assert _identity(pg_config, "u") == {"id"}


def test_replica_identity_default_without_primary_key_is_empty(pg_config):
    _exec(pg_config, "CREATE TABLE u (id int UNIQUE NOT NULL, v text)")
    assert _identity(pg_config, "u") == set()


def test_replica_identity_full_is_every_column(pg_config):
    _exec(pg_config, "CREATE TABLE u (id int PRIMARY KEY, email text); ALTER TABLE u REPLICA IDENTITY FULL")
    assert _identity(pg_config, "u") == {"id", "email"}


def test_replica_identity_using_index(pg_config):
    _exec(
        pg_config,
        "CREATE TABLE u (id int PRIMARY KEY, email text NOT NULL); "
        "CREATE UNIQUE INDEX u_email ON u (email); "
        "ALTER TABLE u REPLICA IDENTITY USING INDEX u_email",
    )
    assert _identity(pg_config, "u") == {"email"}


def test_replica_identity_without_the_index_s_include_columns(pg_config):
    # A delete carries the index's key columns alone: a pipeline keyed by an INCLUDE column staged
    # deletes that matched no row.
    _exec(pg_config, "CREATE TABLE u (id int, v int, PRIMARY KEY (id) INCLUDE (v))")
    assert _identity(pg_config, "u") == {"id"}


def test_replica_identity_of_a_deferrable_primary_key_is_empty(pg_config):
    # The server never logs one: an update or a delete of such a table names no row.
    _exec(pg_config, "CREATE TABLE u (id int PRIMARY KEY DEFERRABLE)")
    assert _identity(pg_config, "u") == set()
    _exec(pg_config, "ALTER TABLE u REPLICA IDENTITY FULL")
    assert _identity(pg_config, "u") == {"id"}


def test_replica_identity_nothing_is_empty(pg_config):
    _exec(pg_config, "CREATE TABLE u (id int PRIMARY KEY); ALTER TABLE u REPLICA IDENTITY NOTHING")
    assert _identity(pg_config, "u") == set()


def test_replica_identity_of_a_view_is_unknown(pg_config):
    _exec(pg_config, "CREATE TABLE u (id int PRIMARY KEY); CREATE VIEW uv AS SELECT * FROM u")
    assert _identity(pg_config, "uv") is None


def test_has_unique_key_ignores_include_columns(pg_config):
    # M-09: INCLUDE columns counted as key columns, so UNIQUE (a) INCLUDE (b) didn't
    # cover PK [a] and the pipeline was refused as not unique.
    _exec(pg_config, "CREATE TABLE inc (a int NOT NULL, b int); CREATE UNIQUE INDEX inc_a ON inc (a) INCLUDE (b)")
    assert _has_uk(pg_config, "inc", ["a"]) is True


def test_cdc_prerequisites_report_a_server_without_logical_decoding(pg_config):
    # The default wal_level is 'replica': every CDC run failed, and was retried, until the
    # DBA changed it. Pre-flight and the worker now report it as configuration.
    src = PostgresSource()
    src.connect(pg_config)
    try:
        problems = src.cdc_prerequisite_problems("t")
    finally:
        src.close()
    assert any("wal_level" in p and "logical" in p for p in problems)


def test_cdc_refuses_a_virtual_column_the_pipeline_copies(pg18_config):
    # The log holds nothing for one, so each change wrote NULL over the value the snapshot read.
    _exec(
        pg18_config,
        "CREATE TABLE t (id int PRIMARY KEY, twice int GENERATED ALWAYS AS (id * 2) VIRTUAL, "
        "thrice int GENERATED ALWAYS AS (id * 3) STORED)",
    )
    src = PostgresSource()
    src.connect(pg18_config)
    try:
        every = src.cdc_prerequisite_problems("t")
        src.copied_columns = ["id", "thrice"]
        without = src.cdc_prerequisite_problems("t")
    finally:
        src.close()
    assert [p for p in every if "virtual" in p and "(twice)" in p]
    assert not [p for p in without if "virtual" in p]


def _read_capped(pg_config, state):
    # One capped run: the rows it read and where it stopped, round-tripped through the
    # checkpoint as the executor stores it.
    from ferryman.worker.executor import _serialize_cursor

    src = PostgresSource()
    src.connect(pg_config)
    try:
        rows = [r.data["id"] for r in src.extract("events", read_of(state))]
        resume = src.resume_position()
    finally:
        src.close()
    if resume is not None:
        resume = {"cursor": _serialize_cursor(resume["cursor"]), "key": [_serialize_cursor(v) for v in resume["key"]]}
    return rows, resume


def _capped_state(cursor_value=None, inclusive=True, resume=None, limit=3):
    state = {
        "cursor_column": "t",
        "cursor_value": cursor_value,
        "inclusive": inclusive,
        "row_limit": limit,
        "key_columns": ["id"],
    }
    if resume is not None:
        state["resume"] = resume
    return state


def test_a_capped_read_goes_in_cursor_then_key_order_with_nulls_last(pg_config):
    # Ties on the cursor straddle the cap: the key orders them, so none is read twice or lost.
    _exec(pg_config, "CREATE TABLE events (id int PRIMARY KEY, t timestamptz)")
    _exec(
        pg_config,
        """INSERT INTO events VALUES
        (5, '2026-01-01'), (2, '2026-01-01'), (9, '2026-01-01'), (1, '2026-01-01'),
        (4, '2026-01-02'), (3, NULL), (7, '2026-01-03'), (8, NULL), (6, '2026-01-02')""",
    )
    chunks, resume = [], None
    for _ in range(20):  # a position that doesn't move would read the same rows forever
        rows, resume = _read_capped(pg_config, _capped_state(resume=resume))
        chunks.append(rows)
        if resume is None:
            break
    else:
        pytest.fail(f"never reached the end: {chunks[:3]}")
    assert chunks == [[1, 2, 5], [9, 4, 6], [7, 3, 8], []]


def test_a_capped_read_stops_short_of_the_cap_at_the_end(pg_config):
    _exec(pg_config, "CREATE TABLE events (id int PRIMARY KEY, t int)")
    _exec(pg_config, "INSERT INTO events VALUES (1, 10), (2, 20)")
    assert _read_capped(pg_config, _capped_state()) == ([1, 2], None)


def test_a_capped_read_carries_on_inside_the_null_cursors(pg_config):
    _exec(pg_config, "CREATE TABLE events (id int PRIMARY KEY, t int)")
    _exec(pg_config, "INSERT INTO events VALUES (1, 10), (2, NULL), (3, NULL), (4, NULL)")
    rows, resume = _read_capped(pg_config, _capped_state(limit=2))
    assert (rows, resume) == ([1, 2], {"cursor": None, "key": [2]})
    assert _read_capped(pg_config, _capped_state(limit=2, resume=resume)) == ([3, 4], {"cursor": None, "key": [4]})
    assert _read_capped(pg_config, _capped_state(limit=2, resume={"cursor": None, "key": [4]})) == ([], None)


@pytest.mark.parametrize("inclusive, expected", [(True, [2, 3]), (False, [3, 4])])
def test_a_capped_read_without_a_position_starts_at_the_watermark(pg_config, inclusive, expected):
    _exec(pg_config, "CREATE TABLE events (id int PRIMARY KEY, t int)")
    _exec(pg_config, "INSERT INTO events VALUES (1, 10), (2, 20), (3, 30), (4, NULL)")
    rows, _ = _read_capped(pg_config, _capped_state(cursor_value=20, inclusive=inclusive, limit=2))
    assert rows == expected


@pytest.mark.parametrize("kind", ["real", "double precision", "small_real"])
def test_a_capped_read_of_a_real_cursor_and_key_reads_each_row_once(pg_config, kind):
    # A real's mark was compared as a double: 1.1 was read again on every run, and what tied with
    # 0.7 was passed over.
    _exec(pg_config, f"CREATE DOMAIN small_real AS real; CREATE TABLE events (id {kind} PRIMARY KEY, t {kind})")
    _exec(
        pg_config, "INSERT INTO events VALUES (0.1, 0.7), (0.7, 0.7), (1.1, 0.7), (1.3, 1.1), (2.3, NULL), (3.3, NULL)"
    )
    chunks, resume = [], None
    for _ in range(8):
        rows, resume = _read_capped(pg_config, _capped_state(limit=1, resume=resume))
        chunks += rows
        if resume is None:
            break
    assert chunks == [0.1, 0.7, 1.1, 1.3, 2.3, 3.3]
    rows, _ = _read_capped(pg_config, _capped_state(cursor_value=1.1, limit=9))
    assert rows == [1.3, 2.3, 3.3]


def test_a_row_updated_after_its_chunk_is_read_again_later_in_the_pass(pg_config):
    # Why the order is the cursor's: in key order, row 1 moved past the pass's final watermark
    # would never be read again.
    _exec(pg_config, "CREATE TABLE events (id int PRIMARY KEY, t int)")
    _exec(pg_config, "INSERT INTO events VALUES (1, 10), (2, 20), (3, 30), (4, 40)")
    rows, resume = _read_capped(pg_config, _capped_state(limit=2))
    assert rows == [1, 2]
    _exec(pg_config, "UPDATE events SET t = 50 WHERE id = 1")
    rows, resume = _read_capped(pg_config, _capped_state(limit=2, resume=resume))
    assert rows == [3, 4]
    assert _read_capped(pg_config, _capped_state(limit=2, resume=resume)) == ([1], None)


def test_a_capped_read_orders_a_composite_key_after_the_cursor(pg_config):
    _exec(pg_config, "CREATE TABLE events (a int, id int, t int, PRIMARY KEY (a, id))")
    _exec(pg_config, "INSERT INTO events VALUES (2, 1, 10), (1, 2, 10), (1, 1, 10), (1, 3, 20)")
    src = PostgresSource()
    src.connect(pg_config)
    try:
        state = {**_capped_state(limit=2), "key_columns": ["a", "id"]}
        first = [(r.data["a"], r.data["id"]) for r in src.extract("events", read_of(state))]
        resume = src.resume_position()
        second = [(r.data["a"], r.data["id"]) for r in src.extract("events", read_of({**state, "resume": resume}))]
    finally:
        src.close()
    assert (first, resume, second) == ([(1, 1), (1, 2)], {"cursor": 10, "key": [1, 2]}, [(2, 1), (1, 3)])


def _slots(config):
    conn = psycopg2.connect(**config)
    with conn.cursor() as cur:
        cur.execute("SELECT slot_name FROM pg_replication_slots ORDER BY 1")
        names = [s for (s,) in cur.fetchall()]
    conn.close()
    return names


def _drop_all_slots(config):
    for slot in _slots(config):
        _exec(config, f"SELECT pg_drop_replication_slot('{slot}')")


# Physical slots, on the plain server: drop_slots reads and drops them by name, whatever their kind.
def test_drop_slots_drops_only_the_slots_named(pg_config):
    # Another deployment's slots on the same database look the same: only the ones named go (#125).
    _exec(pg_config, "SELECT pg_create_physical_replication_slot('dr_slot_keepme')")
    _exec(pg_config, "SELECT pg_create_physical_replication_slot('dr_slot_dropme')")
    src = PostgresSource()
    src.connect(pg_config)
    try:
        assert src.drop_slots(["dropme", "nosuchslot"]) == {}
        assert src.drop_slots([]) == {}
        assert _slots(pg_config) == ["dr_slot_keepme"]
    finally:
        src.close()
        _drop_all_slots(pg_config)


def test_drop_slots_says_which_it_could_not_drop_and_why(pg_config):
    # A role without REPLICATION sees the slots but can't drop them: the slot stays, holding WAL,
    # and the caller must be told (#160).
    _exec(pg_config, "DROP ROLE IF EXISTS dr_no_replication")
    _exec(pg_config, "CREATE ROLE dr_no_replication LOGIN PASSWORD 'pw'")
    _exec(pg_config, "SELECT pg_create_physical_replication_slot('dr_slot_mine')")
    src = PostgresSource()
    src.connect({**pg_config, "user": "dr_no_replication", "password": "pw"})
    try:
        left = src.drop_slots(["mine"])
    finally:
        src.close()
        _drop_all_slots(pg_config)
        _exec(pg_config, "DROP ROLE dr_no_replication")
    assert list(left) == ["mine"]
    assert left["mine"].startswith("permission denied"), left


class _DroppedByAnotherCleanup:
    # The source's connection, but another cleanup drops the slots between drop_slots' listing
    # and its own drop: the listing's transaction ends with a rollback.
    def __init__(self, conn, config):
        self._real, self._config = conn, config

    def rollback(self):
        self._real.rollback()
        if self._config is not None:
            _drop_all_slots(self._config)
            self._config = None

    def __getattr__(self, name):
        return getattr(self._real, name)


def test_drop_slots_counts_a_slot_another_cleanup_dropped_first_as_dropped(pg_config):
    _exec(pg_config, "SELECT pg_create_physical_replication_slot('dr_slot_mine')")
    src = PostgresSource()
    src.connect(pg_config)
    src._conn = _DroppedByAnotherCleanup(src._conn, pg_config)
    try:
        assert src.drop_slots(["mine"]) == {}
    finally:
        src.close()
        _drop_all_slots(pg_config)


def test_a_run_reads_only_the_columns_it_copies(pg_config):
    # The rest never leave the database (#210): a full read, an incremental one and a capped one.
    _exec(pg_config, "CREATE TABLE people (id int PRIMARY KEY, name text, secret text, updated_at int)")
    _exec(pg_config, "INSERT INTO people VALUES (1, 'Alice', 's1', 10), (2, 'Bob', 's2', 20)")
    src = PostgresSource()
    src.connect(pg_config)
    src.copied_columns = ["id", "name", "updated_at"]
    try:
        full = [r.data for r in src.extract("people", None)]
        since = [r.data for r in src.extract("people", read_of({"cursor_column": "updated_at", "cursor_value": 15}))]
        capped = [
            r.data
            for r in src.extract(
                "people",
                read_of({"cursor_column": "updated_at", "cursor_value": None, "row_limit": 1, "key_columns": ["id"]}),
            )
        ]
    finally:
        src.close()
    assert sorted(full, key=lambda d: d["id"]) == [
        {"id": 1, "name": "Alice", "updated_at": 10},
        {"id": 2, "name": "Bob", "updated_at": 20},
    ]
    assert since == [{"id": 2, "name": "Bob", "updated_at": 20}]
    assert capped == [{"id": 1, "name": "Alice", "updated_at": 10}]


def test_an_empty_schema_setting_is_the_default_schema(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, name text)")
    src = PostgresSource()
    src.connect({**pg_config, "schema": ""})
    try:
        assert set(src.discover("users").columns) == {"id", "name"}
    finally:
        src.close()


@pytest.mark.parametrize(
    "state",
    [
        None,
        {"cursor_column": "id", "cursor_value": None, "inclusive": True},
        {"cursor_column": "id", "cursor_value": None, "inclusive": True, "row_limit": 2, "key_columns": ["id"]},
    ],
)
def test_a_read_that_has_ended_holds_no_lock_on_the_source_table(pg_config, state):
    # #259: the read's transaction stayed open until close(), after the destination's merge, so
    # the session held ACCESS SHARE on the table all that time and an ALTER TABLE waited behind it.
    _exec(
        pg_config,
        "CREATE TABLE users (id int PRIMARY KEY, name text); INSERT INTO users VALUES (1, 'a'), (2, 'b'), (3, 'c')",
    )
    src = PostgresSource()
    src.connect(pg_config)
    try:
        assert len(list(src.extract("users", read_of(state)))) == (2 if state and "row_limit" in state else 3)

        assert src._conn.get_transaction_status() == psycopg2.extensions.TRANSACTION_STATUS_IDLE
        _exec(pg_config, "SET lock_timeout = '2s'; ALTER TABLE users ADD COLUMN note text")
    finally:
        src.close()


class _CountingConnection:
    # Stands in for the source's connection: counts the statements a change costs.
    def __init__(self, columns):
        self.statements = []
        self._columns = columns

    def cursor(self):
        conn = self

        class _Cursor:
            description = [type("D", (), {"name": c})() for c in conn._columns]

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, statement, params=None):
                conn.statements.append(statement)

            def fetchone(self):
                return None

        return _Cursor()

    def rollback(self):
        pass


def _update(columns: dict, identity: dict) -> dict:
    def cols(values):
        return [{"name": k, "type": "text", "value": v} for k, v in values.items()]

    return {"action": "U", "schema": "public", "table": "t", "columns": cols(columns), "identity": cols(identity)}


def _parsed(key, change, columns=("id", "name", "note")):
    src = PostgresSource()
    src._conn = _CountingConnection(columns)
    src._cdc_key = key
    records = [r for _ in range(3) for r in src._parse_change(change, "t", "public", "t")]
    return [(r.operation.value, r.data) for r in records], len(src._conn.statements)


def test_an_update_under_replica_identity_full_is_one_staged_row_and_no_statement():
    # #260: "identity" is the whole old row there, so comparing all of it called every UPDATE a
    # key change: a DELETE staged beside it, and the source asked for its columns each time.
    change = _update({"id": "1", "name": "new", "note": "n"}, {"id": "1", "name": "old", "note": "n"})

    records, statements = _parsed(["id"], change)

    assert records == [("UPDATE", {"id": "1", "name": "new", "note": "n"})] * 3
    assert statements == 0


def test_a_change_of_the_pipeline_s_key_still_deletes_the_old_row():
    full = _update({"id": "2", "name": "a", "note": "n"}, {"id": "1", "name": "a", "note": "n"})
    records, _ = _parsed(["id"], full)
    assert records[:2] == [
        ("DELETE", {"id": "1", "name": "a", "note": "n"}),
        ("UPDATE", {"id": "2", "name": "a", "note": "n"}),
    ]

    # The default identity logs only the old key, and only when it changed: the table's columns
    # are asked for once a run, then the old row each time.
    default = _update({"id": "2", "name": "a"}, {"id": "1"})
    records, statements = _parsed(["id"], default)
    assert [op for op, _ in records] == ["DELETE", "UPDATE"] * 3
    assert statements == 1 + 3


@pytest.mark.parametrize("key", [None, ["email"]])
def test_without_the_key_in_the_identity_any_changed_column_counts(key):
    # A read given no key, or a key "identity" doesn't hold, can't tell: it keeps the DELETE.
    change = _update({"id": "1", "name": "new", "note": "n"}, {"id": "1", "name": "old", "note": "n"})
    records, _ = _parsed(key, change)
    assert [op for op, _ in records] == ["DELETE", "UPDATE"] * 3


def test_a_value_a_view_fails_on_while_planning_names_no_value(pg_config):
    # Postgres folds a view's constant expression while planning, which a named cursor's DECLARE
    # does: the read fails before any row, its message quoting the value. A configuration error
    # naming the condition, as a failure while fetching is.
    import traceback

    from ferryman.errors import PipelineConfigError

    _exec(pg_config, "CREATE TABLE public.raw (id integer PRIMARY KEY)")
    _exec(pg_config, "INSERT INTO public.raw VALUES (1)")
    _exec(pg_config, "CREATE VIEW public.folded AS SELECT id, ('SECRET-' || '4714')::integer AS n FROM public.raw")
    src = PostgresSource()
    src.connect(pg_config)
    try:
        with pytest.raises(PipelineConfigError, match="invalid text representation") as failed:
            list(src.extract("folded", None))
    finally:
        src.close()
    assert "SECRET-4714" not in "".join(traceback.format_exception(failed.value))


@pytest.mark.parametrize("cap", [None, 10], ids=["whole", "capped"])
def test_a_watermark_whose_kind_the_column_cant_compare_with_names_no_value(pg_config, cap):
    # The cursor column became text since a run stored an integer watermark: it casts to text
    # alone, but `text >= integer` has no operator (UndefinedFunction, not a DataError), and the
    # query Postgres quotes holds the watermark.
    import traceback

    from ferryman.errors import PipelineConfigError

    _exec(pg_config, "CREATE TABLE public.retyped (id integer PRIMARY KEY, seq text)")
    _exec(pg_config, "INSERT INTO public.retyped VALUES (1, 'a')")
    state = {"cursor_column": "seq", "cursor_value": 987654321, "inclusive": True}
    if cap:
        state |= {"row_limit": cap, "key_columns": ["id"]}
    src = PostgresSource()
    src.connect(pg_config)
    try:
        with pytest.raises(PipelineConfigError, match="The watermark, a whole number, isn't a value of") as failed:
            list(src.extract("retyped", read_of(state)))
    finally:
        src.close()
    assert "987654321" not in "".join(traceback.format_exception(failed.value))


@pytest.mark.parametrize("cap", [None, 10], ids=["whole", "capped"])
def test_a_view_that_fails_while_planning_isnt_blamed_on_a_good_watermark(pg_config, cap):
    # A valid watermark is bound, or a capped read's first part binds none: the view's own cast
    # fails at DECLARE, and restarting can't fix that, so the message names the view's condition.
    from ferryman.errors import PipelineConfigError

    _exec(pg_config, "CREATE TABLE public.raw2 (id integer PRIMARY KEY)")
    _exec(pg_config, "INSERT INTO public.raw2 VALUES (1)")
    _exec(pg_config, "CREATE VIEW public.folded2 AS SELECT id, ('SECRET-' || '4716')::integer AS n FROM public.raw2")
    state = {"cursor_column": "id", "inclusive": True}
    if cap:
        state |= {"row_limit": cap, "key_columns": ["id"]}
    else:
        state["cursor_value"] = 0
    src = PostgresSource()
    src.connect(pg_config)
    try:
        with pytest.raises(PipelineConfigError, match="failed on a value it holds: invalid text representation"):
            list(src.extract("folded2", read_of(state)))
    finally:
        src.close()


def test_a_cancel_while_the_watermark_is_checked_stops_the_read(pg_config, mocker):
    # The heartbeat cancels once: one that lands on the watermark's check must stop the read,
    # never be taken for a cast the check can't attempt, after which the read would start anyway.
    import psycopg2.extensions

    _exec(pg_config, "CREATE TABLE public.checked (id integer PRIMARY KEY, seq integer)")
    _exec(pg_config, "INSERT INTO public.checked VALUES (1, 1)")
    src = PostgresSource()
    src.connect(pg_config)
    real = src._conn

    class Cursor:
        def __init__(self, cur):
            self._cur = cur

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._cur.close()

        def execute(self, query, params=None):
            if "CAST" in (query if isinstance(query, str) else query.as_string(real)):
                raise psycopg2.extensions.QueryCanceledError("canceling statement due to user request")
            return self._cur.execute(query, params)

        def __getattr__(self, name):
            return getattr(self._cur, name)

    class Connection:
        def cursor(self, *args, **kwargs):
            return Cursor(real.cursor(*args, **kwargs)) if not args and not kwargs else real.cursor(*args, **kwargs)

        def __getattr__(self, name):
            return getattr(real, name)

    src._conn = Connection()
    read = mocker.spy(src, "_yield_rows")
    try:
        with pytest.raises(psycopg2.extensions.QueryCanceledError):
            list(src.extract("checked", read_of({"cursor_column": "seq", "cursor_value": 0, "inclusive": True})))
    finally:
        src._conn = real
        src.close()
    read.assert_not_called()


def test_a_percent_sign_in_a_name_is_part_of_it(pg_config):
    with psycopg2.connect(**pg_config) as conn, conn.cursor() as cur:
        cur.execute('CREATE TABLE "t%s" (id int PRIMARY KEY, "a%b" int)')
        cur.execute('INSERT INTO "t%s" VALUES (1, 1), (2, 2), (3, NULL)')
    conn.close()
    src = PostgresSource()
    src.connect(pg_config)
    try:
        state = {"cursor_column": "a%b", "cursor_value": 2, "inclusive": True}
        assert [r.data for r in src.extract("t%s", read_of(state))] == [{"id": 2, "a%b": 2}, {"id": 3, "a%b": None}]
        capped = {**state, "key_columns": ["id"], "row_limit": 1, "resume": {"cursor": 1, "key": [1]}}
        assert [r.data["id"] for r in src.extract("t%s", read_of(capped))] == [2]
    finally:
        src.close()


def test_a_later_part_of_a_capped_read_starts_where_the_last_one_ended(pg_config):
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("CREATE TABLE far (id int PRIMARY KEY, c int)")
        cur.execute("INSERT INTO far SELECT g, CASE WHEN g % 100 > 0 THEN g / 10 END FROM generate_series(1, 20000) g")
        cur.execute("CREATE INDEX ON far (c, id)")
        cur.execute("ANALYZE far")
    conn.close()
    src = PostgresSource()
    src.connect(pg_config)
    plans = []
    yield_rows = src._yield_rows

    def planned(stream, query, *args):
        with src._conn.cursor() as cur:
            cur.execute(psycopg2.sql.SQL("EXPLAIN (ANALYZE, FORMAT JSON) ") + query)
            plans.append(json.dumps(cur.fetchone()[0]))
        return yield_rows(stream, query, *args)

    src._yield_rows = planned
    try:
        resume, read = None, []
        for _ in range(5):
            state = {"cursor_column": "c", "key_columns": ["id"], "row_limit": 5000, "resume": resume}
            read += [r.data for r in src.extract("far", read_of(state))]
            resume = src.resume_position()
        assert [r["id"] for r in read] == [i for i in range(1, 20001) if i % 100] + list(range(100, 20001, 100))
        assert resume is None
        assert set(re.findall(r'"Rows Removed by Filter": (\d+)', "".join(plans))) <= {"0"}
    finally:
        src.close()
