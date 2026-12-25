import threading
import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock

import psycopg2
import pyarrow as pa
import pytest

from ferryman.connectors.base import IncrementalRead
from ferryman.connectors.destinations.postgres import PostgresDestination
from ferryman.connectors.registry import ConnectorRegistry
from ferryman.connectors.sources import postgres as source_module
from ferryman.connectors.sources.postgres import PostgresSource, _copied_out, _text_table
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.enums import (
    DeleteStrategy,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    TypeChangePolicy,
    WriteMode,
)
from ferryman.errors import PipelineConfigError
from ferryman.records import Batch
from ferryman.worker.executor import RunExecutor
from tests.made import claimed_run

# A full read goes from PostgreSQL to PostgreSQL two ways: as records, each value a Python object
# written out again, and as batches of the server's own text. The record path is the one every
# rule was learned on, so it is the measure: the same source table is loaded both ways, and the
# two final tables must hold the same thing, column by column, as text.


class RecordsOnly(PostgresSource):
    # The source as it reads when it hands nothing over as batches.
    batch_text = None


# Every type a column can travel as, each with the values that have gone wrong somewhere before.
_TYPES = {
    "small": ("smallint", ["-32768", "32767", "0"]),
    "whole": ("integer", ["-2147483648", "2147483647"]),
    "big": ("bigint", ["-9223372036854775808", "9223372036854775807"]),
    "exact": ("numeric(38,10)", ["12345678901234567890.1234567890", "-0.0000000001", "0"]),
    "any_number": ("numeric", ["'NaN'", "'Infinity'", "'-Infinity'", "1e-30", "1.10", "1.1", "0.00"]),
    "single": ("real", ["'NaN'", "1.1", "-0.0", "3.4028235e38"]),
    "double": ("double precision", ["'Infinity'", "'-Infinity'", "0.1", "1e-320", "-0.0"]),
    "truth": ("boolean", ["true", "false"]),
    "body": (
        "text",
        ["''", "' '", "'NULL'", "'NaN'", "E'\\\\N'", "E'\\\\\\\\N'", "E'a\\tb'", "E'a\\nb'", "E'a\\r\\nb'"],
    ),
    "more_text": (
        "text",
        ["E'back\\\\slash'", "E'\\\\n as written'", "E'\\\\\\\\n'", "'quo\"te'", "'com,ma'", "E'\\b\\f\\v'"],
    ),
    "wide_text": ("text", ["'Zoë 中文 😀'", "E'\\\\.'", "'\"\"'", "E'trailing\\\\'", "repeat('x', 100000)"]),
    "short": ("character varying(20)", ["''", "'twenty characters ok'"]),
    "padded": ("character(5)", ["'ab'", "''"]),
    "bytes_": ("bytea", ["'\\x'", "'\\x00ff5c'", "decode(repeat('00', 5000), 'hex')"]),
    "day": ("date", ["'infinity'", "'-infinity'", "'4713-01-01 BC'", "'9999-12-31'", "'0001-01-01'"]),
    "moment": (
        "timestamp",
        ["'infinity'", "'0044-03-15 BC'", "'294276-12-31 23:59:59.999999'", "'2024-02-29 12:00:00.123456'"],
    ),
    "instant": ("timestamptz", ["'-infinity'", "'2024-02-29 12:00:00.123456+02'", "'0001-01-01 00:00:00+00'"]),
    "clock": ("time", ["'24:00:00'", "'00:00:00'", "'12:34:56.123456'"]),
    "zoned_clock": ("timetz", ["'23:59:59.999999+05:30'", "'12:00:00-08'"]),
    "span": ("interval", ["'1 year 2 mons 3 days 04:05:06.789'", "'-1 mons +2 days'", "'00:00:00'"]),
    "id_": ("uuid", ["'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'"]),
    "doc": ("jsonb", ['\'{"a": 1.10, "b": 1e400}\'', "'null'", "'\"txt\"'", '\'[1, {"k": "\\\\u0041\\\\n"}]\'']),
    "raw_doc": ("json", ["'{\"a\" : 1.0 }'", "'[1,  2]'", '\'{"dup": 1, "dup": 2}\'']),
    "numbers": ("integer[]", ["'{1,NULL,3}'", "'{}'", "'{{1,2},{3,4}}'"]),
    "exact_numbers": ("numeric[]", ["'{1.10,2.000,NaN}'"]),
    "words": ("text[]", [r"""'{"a b","",NULL,"NULL","q\"uote","back\\slash"}'"""]),
    "moments": ("timestamptz[]", ["'{\"2024-02-29 12:00:00+02\",infinity}'"]),
    "address": ("inet", ["'10.0.0.1/24'", "'::1'"]),
    "hardware": ("macaddr", ["'08:00:2b:01:02:03'"]),
    "network": ("cidr", ["'10.0.0.0/8'"]),
    "zoned_clocks": ("time with time zone[]", ["'{12:00:00+02}'"]),
    "spans": ("interval[]", ['\'{"1 day","-1 mons +2 days"}\'']),
    "byte_lists": ("bytea[]", [r"""'{"\\x00ff"}'"""]),
    "ids": ("uuid[]", ["'{a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11}'"]),
    "docs": ("jsonb[]", ["ARRAY['{\"a\": 1.10}'::jsonb, 'null'::jsonb]"]),
    "days": ("date[]", ["'{2024-02-01,infinity}'"]),
    "truths": ("boolean[]", ["'{t,f,NULL}'"]),
    "doubles": ("double precision[]", ["'{0.1,NaN,Infinity}'"]),
    "padded_list": ("character(3)[]", ["'{ab,c}'"]),
    "whole_seconds": ("timestamp(0) without time zone", ["'2024-02-01 10:00:00.6'"]),
    "millis": ("timestamp(3) with time zone", ["'2024-02-01 10:00:00.1236+00'"]),
    "centis": ("time(2) without time zone", ["'10:00:00.126'"]),
}

# Types the destination holds as plain text, which a record carries as the server's own text
# (psycopg2 has no reader for them, or the source keeps the text on purpose): the batch's text is
# that same text, so a table with these goes by batches.
_CARRIED_AS_TEXT = {
    "money_": ("money", ["'$1,234.56'", "'-$0.01'"]),
    "whole_range": ("int4range", ["'[1,5)'", "'empty'", "'(,)'"]),
    "ranges": ("int4range[]", ["'{\"[1,5)\",empty}'"]),
    "mood": ("src.batch_mood", ["'ok'", "'so so'"]),
    "markup": ("xml", ["'<a b=\"1\">t</a>'"]),
    "bits": ("bit(4)", ["'1010'"]),
    "more_bits": ("bit varying(8)", ["'101'", "''"]),
    "search": ("tsvector", ["'a:1 b:2'"]),
    "moods": ("src.batch_mood[]", ["'{ok,\"so so\"}'", "'[0:1]={ok,ok}'"]),
    "pair": ("src.batch_pair", ["'(1,\"a b\")'", "E'(,\"back\\\\slash\\ttab\")'"]),
    "spot": ("point", ["'(1.5,2)'"]),
    "months": ("interval year to month", ["'1 year 2 mons'", "'-3 mons'"]),
    "graded": ("src.batch_grade", ["'so so'"]),
    "labeled": ("src.batch_label", ["''", "'NULL'", "E'a\\tb\\\\N'"]),
}

# Types it holds as plain text that a record carries as something Python made, written out as
# Python renders it (a list as JSON, a domain's time in ISO 8601). Rows loaded before hold that
# form: a table with one of these stays on records.
_CARRIED_AS_A_VALUE = {
    "names": ("name[]", ["'{a,b}'", "'{\"a b\",NULL}'"]),
    "stamped": ("src.batch_stamp", ["'2024-02-29 12:00:00.123456+02'", "'infinity'"]),
    "counted": ("src.batch_count", ["'7'"]),
}


def _connect(pg_config):
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    return conn


def _make_types(cur):
    cur.execute("CREATE SCHEMA src; CREATE SCHEMA by_records; CREATE SCHEMA by_batches")
    cur.execute("CREATE TYPE src.batch_mood AS ENUM ('ok', 'so so')")
    cur.execute("CREATE TYPE src.batch_pair AS (a integer, b text); CREATE DOMAIN src.batch_stamp AS timestamptz")
    cur.execute("CREATE DOMAIN src.batch_grade AS src.batch_mood; CREATE DOMAIN src.batch_label AS text")
    cur.execute("CREATE DOMAIN src.batch_count AS integer")


def _make_source(pg_config, types=None):
    types = types or _TYPES
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        _make_types(cur)
        columns = ", ".join(f"{name} {kind}" for name, (kind, _) in types.items())
        cur.execute(f"CREATE TABLE src.things (id integer PRIMARY KEY, {columns})")
        row = 0
        for name, (_, values) in types.items():
            for value in values:
                row += 1
                cur.execute(f"INSERT INTO src.things (id, {name}) VALUES ({row}, {value})")
        # One row with a value in every column, and one of nothing but its key.
        every = ", ".join(values[-1] for _, values in types.values())
        cur.execute(f"INSERT INTO src.things VALUES ({row + 1}, {every})")
        cur.execute(f"INSERT INTO src.things (id) VALUES ({row + 2})")
    conn.close()
    return row + 2


def _pipeline(session, tenant, pg_config, target: str, stream: str = "things", key=("id",), **more):
    made = []
    for role, schema in (("source", "src"), ("destination", target)):
        made.append(
            Connection(
                is_source=role == "source",
                is_destination=role == "destination",
                id=uuid.uuid4(),
                tenant_id=tenant.id,
                name=f"{role} {target} {uuid.uuid4().hex[:6]}",
                connector="postgres",
                config={**pg_config, "schema": schema},
            )
        )
    session.add_all(made)
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"to {target} {uuid.uuid4().hex[:6]}",
        source_config_id=made[0].id,
        destination_config_id=made[1].id,
        stream=stream,
        primary_key_columns=list(key),
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
        **{"read_strategy": ReadStrategy.FULL_LOAD, "write_mode": WriteMode.MERGE, **more},
    )
    session.add(pipeline)
    session.flush()
    return pipeline


class Counted(PostgresDestination):
    # The destination, saying which way its rows came.
    ways: list[str] = []

    def write_staging(self, staging_table, records):
        Counted.ways.append("records")
        return super().write_staging(staging_table, records)

    def write_batch(self, staging_table, batch):
        Counted.ways.append("batches")
        return super().write_batch(staging_table, batch)


def _run(session, pipeline, source=PostgresSource):
    registry = ConnectorRegistry()
    registry.register_source(source)
    registry.register_destination(Counted)
    run = claimed_run(session, pipeline)
    RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=7).execute(run.id)
    session.refresh(run)
    return run


def _both_ways(session, tenant, pg_config, **settings):
    Counted.ways = []
    by_records = _run(session, _pipeline(session, tenant, pg_config, "by_records", **settings), RecordsOnly)
    assert set(Counted.ways) == {"records"}
    Counted.ways = []
    by_batches = _run(session, _pipeline(session, tenant, pg_config, "by_batches", **settings))
    assert set(Counted.ways) == {"batches"}
    assert by_records.status == RunStatus.SUCCEEDED, by_records.error_message
    assert by_batches.status == RunStatus.SUCCEEDED, by_batches.error_message
    return by_records, by_batches


def _differing(pg_config, table: str, columns, key: str = "id") -> list:
    # The key and column of every value the two final tables don't both hold as one text, a NULL
    # against a value included. By text: several of these types have no equality of their own.
    conn = _connect(pg_config)
    found = []
    with conn.cursor() as cur:
        for column in columns:
            cur.execute(
                f'SELECT COALESCE(r."{key}", b."{key}")::text FROM by_records."{table}" r '
                f'FULL JOIN by_batches."{table}" b ON r."{key}" = b."{key}" '
                f'WHERE r."{column}"::text IS DISTINCT FROM b."{column}"::text '
                f'OR r."{key}" IS NULL OR b."{key}" IS NULL'
            )
            found += [(k, column) for (k,) in cur.fetchall()]
    conn.close()
    return found


def _column_types(pg_config, schema: str, table: str) -> dict:
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT a.attname, format_type(a.atttypid, a.atttypmod) FROM pg_attribute a "
            "JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped",
            (schema, table),
        )
        types = dict(cur.fetchall())
    conn.close()
    return types


def test_every_value_lands_as_the_record_path_lands_it(pg_config, session, tenant):
    rows = _make_source(pg_config)
    by_records, by_batches = _both_ways(session, tenant, pg_config)

    assert by_records.records_extracted == by_batches.records_extracted == rows
    assert by_records.records_written == by_batches.records_written == rows
    assert _column_types(pg_config, "by_records", "things") == _column_types(pg_config, "by_batches", "things")
    assert _differing(pg_config, "things", ["id", *_TYPES]) == []


def test_text_a_record_carries_as_the_server_wrote_it_lands_the_same_by_batches(pg_config, session, tenant):
    rows = _make_source(pg_config, _CARRIED_AS_TEXT)
    by_records, by_batches = _both_ways(session, tenant, pg_config)

    assert by_records.records_written == by_batches.records_written == rows
    types = _column_types(pg_config, "by_batches", "things")
    assert {types[name] for name in _CARRIED_AS_TEXT} == {"text"}
    assert types == _column_types(pg_config, "by_records", "things")
    assert _differing(pg_config, "things", ["id", *_CARRIED_AS_TEXT]) == []


def _loaded_by_records_then_again(session, pipeline):
    Counted.ways = []
    first = _run(session, pipeline, RecordsOnly)
    assert set(Counted.ways) == {"records"}
    Counted.ways = []
    again = _run(session, pipeline)
    assert first.status == again.status == RunStatus.SUCCEEDED, again.error_message
    return first, again, set(Counted.ways)


def test_rows_with_such_text_loaded_by_records_are_matched_when_loaded_again_by_batches(pg_config, session, tenant):
    rows = _make_source(pg_config, _CARRIED_AS_TEXT)
    first, again, ways = _loaded_by_records_then_again(session, _pipeline(session, tenant, pg_config, "by_batches"))

    assert ways == {"batches"}
    assert (first.records_written, again.records_written) == (rows, 0)


def test_rows_keyed_by_such_text_are_matched_when_loaded_again_by_batches(pg_config, session, tenant):
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        _make_types(cur)
        cur.execute(
            "CREATE TABLE src.things (mood src.batch_mood, span int4range, n integer, PRIMARY KEY (mood, span))"
        )
        cur.execute("INSERT INTO src.things VALUES ('ok', '[1,5)', 1), ('so so', 'empty', 2), ('ok', '(,)', 3)")
    conn.close()
    pipeline = _pipeline(session, tenant, pg_config, "by_batches", key=("mood", "span"))
    first, again, ways = _loaded_by_records_then_again(session, pipeline)

    assert ways == {"batches"}
    assert (first.records_written, again.records_written) == (3, 0)


def test_a_table_with_a_column_a_record_carries_as_a_value_stays_on_records(pg_config, session, tenant):
    # Rows a run loaded as records hold a list as JSON and a domain's time in ISO 8601, where
    # the server's text is {a,b} and a space: loaded again by batches, every such row would
    # change, and one keyed by such a column would be inserted a second time.
    rows = _make_source(pg_config, {**_CARRIED_AS_TEXT, **_CARRIED_AS_A_VALUE})
    first, again, ways = _loaded_by_records_then_again(session, _pipeline(session, tenant, pg_config, "by_batches"))

    assert ways == {"records"}
    assert (first.records_written, again.records_written) == (rows, 0)


@pytest.mark.parametrize("held", sorted(_CARRIED_AS_A_VALUE))
def test_each_column_carried_as_a_value_alone_keeps_a_read_on_records(pg_config, session, tenant, held):
    _make_source(pg_config, {held: _CARRIED_AS_A_VALUE[held]})
    Counted.ways = []
    run = _run(session, _pipeline(session, tenant, pg_config, "by_batches"))

    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert set(Counted.ways) == {"records"}


def test_the_source_says_which_columns_a_record_carries_as_text(pg_config):
    _make_source(pg_config, {**_TYPES, **_CARRIED_AS_TEXT, **_CARRIED_AS_A_VALUE})
    source = _source(pg_config)
    try:
        every = ["id", *_TYPES, *_CARRIED_AS_TEXT, *_CARRIED_AS_A_VALUE, "no_such_column"]
        carried = source.carried_as_text("things", every)
        assert source.discover("things").columns["id"] == "integer"
    finally:
        source.close()

    assert set(_CARRIED_AS_TEXT) <= carried
    assert not carried & set(_CARRIED_AS_A_VALUE)
    assert {"body", "short", "padded", "span", "id_", "ids", "address"} <= carried
    assert not carried & {"id", "whole", "day", "moment", "numbers", "words", "doc", "spans", "no_such_column"}


def test_bytes_land_as_a_record_lands_them_where_the_source_writes_them_escaped(pg_config, session, tenant):
    # With bytea_output = escape a record carries a composite's bytea as \\000\\377, and a column
    # held as text keeps those characters, a key among them. A bytea column itself is the same
    # bytes from either form.
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA by_batches; CREATE TYPE src.batch_blob AS (n integer, raw bytea)")
        cur.execute("CREATE TABLE src.things (blob src.batch_blob PRIMARY KEY, raw bytea, raws bytea[])")
        cur.execute(
            "INSERT INTO src.things VALUES (ROW(1, '\\x00ff5c'), '\\x00ff5c', ARRAY['\\x00ff5c'::bytea]), "
            "(ROW(2, 'plain'), 'plain', NULL)"
        )
        cur.execute("SELECT current_database()")
        database = cur.fetchone()[0]
        cur.execute(f"ALTER DATABASE \"{database}\" SET bytea_output = 'escape'")
    conn.close()
    try:
        pipeline = _pipeline(session, tenant, pg_config, "by_batches", key=("blob",))
        first, again, ways = _loaded_by_records_then_again(session, pipeline)
    finally:
        conn = _connect(pg_config)
        with conn.cursor() as cur:
            cur.execute(f'ALTER DATABASE "{database}" RESET bytea_output')
        conn.close()

    assert ways == {"batches"}
    assert (first.records_written, again.records_written) == (2, 0)
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*), count(*) FILTER (WHERE raw IN ('\\x00ff5c', 'plain')) FROM by_batches.things")
        assert cur.fetchone() == (2, 2)
    conn.close()


def test_an_interval_lands_as_its_value_whatever_style_the_source_database_sets(pg_config, session, tenant):
    # sql_standard writes -1 day -2 hours as "-1 2:00:00", which a server on the default style
    # reads back as -1 day +2 hours. The source asks for the default style as it connects, so
    # both paths carry the same text and it is the right value.
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA by_records; CREATE SCHEMA by_batches")
        cur.execute(
            "CREATE TABLE src.things (span interval PRIMARY KEY, months interval year to month, spans interval[])"
        )
        cur.execute(
            "INSERT INTO src.things VALUES ('-1 day -2 hours', '-1 year -2 mons', '{\"-1 day -2 hours\"}'), "
            "('1 year 2 mons 3 days 04:05:06', '1 year 2 mons', NULL), ('-1 mons +2 days', NULL, '{}')"
        )
        cur.execute("SELECT current_database()")
        database = cur.fetchone()[0]
        cur.execute(f"ALTER DATABASE \"{database}\" SET IntervalStyle = 'sql_standard'")
    conn.close()
    try:
        _both_ways(session, tenant, pg_config, key=("span",))
        again = _run(session, _pipeline(session, tenant, pg_config, "by_records", key=("span",)))
    finally:
        conn = _connect(pg_config)
        with conn.cursor() as cur:
            cur.execute(f'ALTER DATABASE "{database}" RESET IntervalStyle')
        conn.close()

    # Loaded by records, then again by batches into the same table: every row is matched.
    assert again.status == RunStatus.SUCCEEDED, again.error_message
    assert again.records_written == 0
    assert _differing(pg_config, "things", ["span", "months", "spans"], key="span") == []
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM by_batches.things b JOIN src.things s ON s.span = b.span "
            "AND s.months::text IS NOT DISTINCT FROM b.months AND s.spans IS NOT DISTINCT FROM b.spans"
        )
        assert cur.fetchone()[0] == 3
        cur.execute("SELECT months FROM by_batches.things WHERE span = '-1 day -2 hours'")
        assert cur.fetchone()[0] == "-1 years -2 mons"
    conn.close()


def test_an_array_that_doesnt_begin_at_1_lands_as_a_record_lands_it(pg_config, session, tenant):
    # psycopg2 hands [0:1]={1,2} on as a list, which was always written {1,2}: PostgreSQL holds
    # the two as different values, so the rows loaded before, keyed by one, would not match.
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA by_records; CREATE SCHEMA by_batches")
        cur.execute("CREATE TABLE src.things (path integer[] PRIMARY KEY, words text[], grid integer[])")
        cur.execute(
            "INSERT INTO src.things VALUES ('[0:1]={1,2}', '[5:6]={a,NULL}', '{{1,2},{3,4}}'), "
            "('{3}', '{}', NULL), ('[-1:-1]={7}', NULL, '{}')"
        )
    conn.close()
    _both_ways(session, tenant, pg_config, key=("path",))

    assert _differing(pg_config, "things", ["path", "words", "grid"], key="path") == []
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("SELECT path::text, words::text FROM by_batches.things ORDER BY path")
        landed = cur.fetchall()
    conn.close()
    assert landed == [("{1,2}", "{a,NULL}"), ("{3}", "{}"), ("{7}", None)]


def test_rows_keyed_by_such_an_array_are_matched_when_loaded_again_by_batches(pg_config, session, tenant):
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA by_batches")
        cur.execute("CREATE TABLE src.things (path integer[] PRIMARY KEY, n integer)")
        cur.execute("INSERT INTO src.things VALUES ('[0:1]={1,2}', 1), ('{3}', 2)")
    conn.close()
    pipeline = _pipeline(session, tenant, pg_config, "by_batches", key=("path",))
    Counted.ways = []
    first = _run(session, pipeline, RecordsOnly)
    again = _run(session, pipeline)

    assert first.status == again.status == RunStatus.SUCCEEDED, again.error_message
    assert Counted.ways == ["records", "batches"]
    assert (first.records_written, again.records_written) == (2, 0)


def test_an_array_a_record_carries_as_text_keeps_its_bounds(pg_config, session, tenant):
    # psycopg2 has no list for uuid[]: a record carries the server's text, lower bound and all.
    one, two = "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11", "b0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11"
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA by_batches")
        cur.execute("CREATE TABLE src.things (path uuid[] PRIMARY KEY, n integer)")
        cur.execute(f"INSERT INTO src.things VALUES ('[0:1]={{{one},{two}}}', 1), ('{{{one}}}', 2)")
    conn.close()
    pipeline = _pipeline(session, tenant, pg_config, "by_batches", key=("path",))
    Counted.ways = []
    first = _run(session, pipeline, RecordsOnly)
    again = _run(session, pipeline)

    assert first.status == again.status == RunStatus.SUCCEEDED, again.error_message
    assert Counted.ways == ["records", "batches"]
    assert (first.records_written, again.records_written) == (2, 0)
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("SELECT path::text FROM by_batches.things WHERE n = 1")
        assert cur.fetchone()[0] == f"[0:1]={{{one},{two}}}"
    conn.close()


def test_a_float_key_is_matched_where_the_source_writes_floats_short(pg_config, session, tenant):
    # With extra_float_digits lowered a record carries 0.1 * 3 as 0.3, and rows loaded before are
    # keyed by that: a read by batches takes the float as the same session writes it.
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA by_batches")
        cur.execute("CREATE TABLE src.things (ratio float8 PRIMARY KEY, n integer)")
        cur.execute("INSERT INTO src.things VALUES (0.1::float8 * 3, 1), (0.5, 2)")
        cur.execute("SELECT current_database()")
        database = cur.fetchone()[0]
        cur.execute(f'ALTER DATABASE "{database}" SET extra_float_digits = -3')
    conn.close()
    try:
        pipeline = _pipeline(session, tenant, pg_config, "by_batches", key=("ratio",))
        Counted.ways = []
        first = _run(session, pipeline, RecordsOnly)
        again = _run(session, pipeline)
    finally:
        conn = _connect(pg_config)
        with conn.cursor() as cur:
            cur.execute(f'ALTER DATABASE "{database}" RESET extra_float_digits')
        conn.close()

    assert first.status == again.status == RunStatus.SUCCEEDED, again.error_message
    assert Counted.ways == ["records", "batches"]
    assert (first.records_written, again.records_written) == (2, 0)
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*), count(*) FILTER (WHERE ratio = 0.3::float8) FROM by_batches.things")
        assert cur.fetchone() == (2, 1)
    conn.close()


def test_the_comparison_finds_a_value_that_differs(pg_config, session, tenant):
    # The measure itself: one value changed after the load is found, and so is a row that is missing.
    _make_source(pg_config)
    _both_ways(session, tenant, pg_config)
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("UPDATE by_batches.things SET any_number = NULL WHERE any_number::text = 'NaN'")
        cur.execute("DELETE FROM by_batches.things WHERE id = 2")
    conn.close()

    found = _differing(pg_config, "things", ["any_number"])
    assert ("2", "any_number") in found
    assert len(found) == 2


def test_a_second_load_of_the_same_rows_changes_nothing(pg_config, session, tenant):
    # What the batch path staged compares equal to what it wrote before, whatever its text.
    rows = _make_source(pg_config)
    pipeline = _pipeline(session, tenant, pg_config, "by_batches")
    first = _run(session, pipeline)
    again = _run(session, pipeline)

    assert first.status == again.status == RunStatus.SUCCEEDED, again.error_message
    assert (first.records_written, again.records_written) == (rows, 0)


def test_rows_split_over_many_batches_land_whole_and_in_order(pg_config, session, tenant, monkeypatch):
    # A row never straddles two batches, however small a batch is against its rows.
    monkeypatch.setattr(source_module, "_BATCH_BYTES", 512)
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA by_records; CREATE SCHEMA by_batches")
        cur.execute("CREATE TABLE src.things (id integer PRIMARY KEY, body text, n numeric)")
        cur.execute(
            "INSERT INTO src.things SELECT g, CASE WHEN g % 7 = 0 THEN NULL WHEN g % 5 = 0 THEN '' "
            "ELSE repeat(E'line\\n\\ttab\\\\', (g % 40)::int) END, g / 7.0 FROM generate_series(1, 5000) g"
        )
        cur.execute("INSERT INTO src.things VALUES (5001, repeat('y', 20000), 1)")
    conn.close()
    by_records, by_batches = _both_ways(session, tenant, pg_config)

    assert by_batches.records_extracted == 5001
    assert _differing(pg_config, "things", ["id", "body", "n"]) == []


def test_a_table_of_one_text_column_keeps_its_empty_value(pg_config, session, tenant):
    # Its row is an empty line of COPY's text, which a reader of lines may take for no row at all.
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA by_records; CREATE SCHEMA by_batches")
        cur.execute("CREATE TABLE src.words (word text PRIMARY KEY)")
        cur.execute("INSERT INTO src.words VALUES (''), ('a'), (E'\\\\N'), ('NULL')")
    conn.close()
    by_records, by_batches = _both_ways(session, tenant, pg_config, stream="words", key=("word",))

    assert by_batches.records_written == 4
    assert _differing(pg_config, "words", ["word"], key="word") == []


def test_only_the_chosen_columns_are_read_and_written(pg_config, session, tenant):
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA by_records; CREATE SCHEMA by_batches")
        cur.execute('CREATE TABLE src.things (id integer PRIMARY KEY, left_out text, "Kept Col" text, n integer)')
        cur.execute("INSERT INTO src.things VALUES (1, 'never', 'kept', 5), (2, NULL, NULL, NULL)")
    conn.close()
    _both_ways(session, tenant, pg_config, read_config={"columns": ["n", "id", "Kept Col"]})

    assert "left_out" not in _column_types(pg_config, "by_batches", "things")
    assert _differing(pg_config, "things", ["id", "Kept Col", "n"]) == []


# An incremental read goes both ways too. The same pipeline settings are run twice over, once by
# records and once by batches, with the same changes at the source between runs: each pair of
# runs must read the same rows, save the same watermark and leave the same table.


class _TwoWays:
    def __init__(self, session, tenant, pg_config, cursor="c", **settings):
        settings = {"read_strategy": ReadStrategy.INCREMENTAL, "read_config": {"cursor_column": cursor}, **settings}
        self.session = session
        self.by_records = _pipeline(session, tenant, pg_config, "by_records", **settings)
        self.by_batches = _pipeline(session, tenant, pg_config, "by_batches", **settings)

    def run(self):
        Counted.ways = []
        records = _run(self.session, self.by_records, RecordsOnly)
        assert set(Counted.ways) <= {"records"}
        Counted.ways = []
        batches = _run(self.session, self.by_batches)
        assert set(Counted.ways) <= {"batches"}
        return records, batches


def _same(records, batches) -> bool:
    assert records.status == batches.status == RunStatus.SUCCEEDED, (records.error_message, batches.error_message)
    return (
        records.records_extracted == batches.records_extracted
        and records.records_written == batches.records_written
        and records.read_from == batches.read_from
        and records.checkpoint_data == batches.checkpoint_data
    )


def _cursor_table(pg_config, kind: str, values: list[str]):
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA by_records; CREATE SCHEMA by_batches")
        cur.execute(f"CREATE TABLE src.things (id integer PRIMARY KEY, c {kind}, body text)")
        for n, value in enumerate(values, start=1):
            cur.execute(f"INSERT INTO src.things VALUES ({n}, {value}, 'first')")
    return conn


# A cursor column's type with three values in rising order, then a fourth above them.
_CURSORS = {
    "timestamptz": [
        "'2024-01-01 10:00:00+00'",
        "'2024-01-02 10:00:00.123456+02'",
        "'2024-01-03 00:00:00+00'",
        "'2024-02-01 00:00:00-08'",
    ],
    "timestamp": [
        "'2024-01-01 10:00:00'",
        "'2024-01-02 10:00:00.123456'",
        "'2024-01-03 00:00:00'",
        "'2024-02-01 00:00:00'",
    ],
    "date": ["'2024-01-01'", "'2024-01-02'", "'2024-01-03'", "'2024-02-01'"],
    "integer": ["-5", "0", "7", "2147483647"],
    "bigint": ["1", "2", "9007199254740993", "9223372036854775807"],
    "numeric(20,4)": ["1.5000", "2.2500", "1234567890123456.7891", "1234567890123456.7892"],
    # Neither 0.7 nor 1.1 is a real: compared as a double, one was past its own row, the other short of it.
    "real": ["0.3", "0.5", "0.7", "1.1"],
    "double precision": ["0.3", "0.5", "0.7", "1.1"],
    "uuid": [f"'0000000{n}-9c0b-4ef8-bb6d-6bb9bd380a11'" for n in (1, 2, 3, 4)],
    "text": ["'a'", "'b'", "'c'", "'d'"],
}


@pytest.mark.parametrize("kind", sorted(_CURSORS))
@pytest.mark.parametrize("mode", [WriteMode.MERGE, WriteMode.APPEND])
def test_an_incremental_read_reads_and_saves_the_same_both_ways(pg_config, session, tenant, kind, mode):
    low, middle, high, higher = _CURSORS[kind]
    conn = _cursor_table(pg_config, kind, [low, middle, high, "NULL"])
    two = _TwoWays(session, tenant, pg_config, write_mode=mode)
    first = two.run()

    assert _same(*first)
    assert first[1].records_extracted == 4
    assert first[1].checkpoint_data["cursor_value"] is not None
    with conn.cursor() as cur:
        # A change below the watermark (never read), one at it (read again only under MERGE's >=),
        # a new row at it, one above it, and the row with no cursor value, which is always read.
        cur.execute("UPDATE src.things SET body = 'below' WHERE id = 1")
        cur.execute("UPDATE src.things SET body = 'at' WHERE id = 3")
        cur.execute(f"INSERT INTO src.things VALUES (5, {high}, 'new at'), (6, {higher}, 'above')")
        cur.execute("UPDATE src.things SET body = 'no cursor' WHERE id = 4")
    second = two.run()

    assert _same(*second)
    assert second[1].records_extracted == (4 if mode == WriteMode.MERGE else 2)
    assert second[1].read_from == first[1].checkpoint_data["cursor_value"]
    assert second[1].checkpoint_data["cursor_value"] != first[1].checkpoint_data["cursor_value"]
    third = two.run()
    conn.close()

    # Nothing new: the watermark stays, and only the rows at it or without one are read.
    assert _same(*third)
    assert third[1].checkpoint_data == second[1].checkpoint_data
    assert third[1].records_extracted == (2 if mode == WriteMode.MERGE else 1)
    assert _differing(pg_config, "things", ["id", "c", "body"]) == []


def test_a_time_with_no_end_never_becomes_the_watermark(pg_config, session, tenant):
    # It would be past every later row. Both paths save the highest time that has an end.
    conn = _cursor_table(
        pg_config, "timestamptz", ["'2024-01-01 10:00:00+00'", "'infinity'", "'2024-01-03 00:00:00+00'"]
    )
    conn.close()
    two = _TwoWays(session, tenant, pg_config)
    first = two.run()
    again = two.run()

    assert _same(*first) and _same(*again)
    assert first[1].checkpoint_data["cursor_value"] == "2024-01-03T00:00:00+00:00"
    # The row at the watermark and the one with no end, again.
    assert again[1].records_extracted == 2
    assert _differing(pg_config, "things", ["id", "c", "body"]) == []


def test_a_cursor_of_nothing_but_such_times_saves_no_watermark(pg_config, session, tenant):
    conn = _cursor_table(pg_config, "timestamptz", ["'infinity'", "'infinity'", "NULL"])
    conn.close()
    first = _TwoWays(session, tenant, pg_config).run()

    assert _same(*first)
    assert first[1].checkpoint_data["cursor_value"] is None


def test_not_a_number_never_becomes_the_watermark(pg_config, session, tenant):
    # PostgreSQL orders NaN past every number, so as a watermark it would end the pipeline's
    # reads. A record's highest value depends on where the NaN came in the read; a batch's is
    # always the highest number.
    conn = _cursor_table(pg_config, "numeric", ["1.5", "'NaN'", "7.25"])
    conn.close()
    pipeline = _pipeline(
        session,
        tenant,
        pg_config,
        "by_batches",
        read_strategy=ReadStrategy.INCREMENTAL,
        read_config={"cursor_column": "c"},
    )
    Counted.ways = []
    run = _run(session, pipeline)

    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert set(Counted.ways) == {"batches"}
    assert run.checkpoint_data["cursor_value"] == "7.25"


@pytest.mark.parametrize("kind, mark", [("integer", "secret-value"), ("point", "(1,2)"), ("date", 7)])
def test_a_watermark_the_column_cant_take_is_refused_the_same_both_ways(pg_config, kind, mark):
    # One that doesn't cast to the column, and one that casts but can't be compared with it.
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute(f"CREATE SCHEMA src; CREATE TABLE src.things (id integer PRIMARY KEY, c {kind})")
        cur.execute("INSERT INTO src.things (id) VALUES (1)")
    conn.close()
    read = IncrementalRead(cursor_column="c", cursor_value=mark)
    source = _source(pg_config)
    try:
        with pytest.raises(PipelineConfigError) as by_records:
            list(source.extract("things", read))
        with pytest.raises(PipelineConfigError) as by_batches:
            list(source.extract_batches("things", ["id", "c"], read))
        assert source.discover("things").columns["id"] == "integer"
    finally:
        source.close()

    assert str(by_batches.value) == str(by_records.value)
    assert "secret-value" not in str(by_batches.value)
    assert by_batches.value.__cause__ is None


def test_a_cursor_column_whose_type_has_no_order_is_refused_at_the_first_read(pg_config):
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE TABLE src.things (id integer PRIMARY KEY, c json)")
        cur.execute("INSERT INTO src.things VALUES (1, '{\"secret\": 1}')")
    conn.close()
    source = _source(pg_config)
    try:
        with pytest.raises(PipelineConfigError) as refused:
            list(source.extract_batches("things", ["id", "c"], IncrementalRead(cursor_column="c")))
        assert source.discover("things").columns["id"] == "integer"
    finally:
        source.close()

    assert str(refused.value) == (
        "src.things's c can't be a cursor column: its type has no order, so no read can start after a value of it"
    )
    assert refused.value.__cause__ is None


def test_a_capped_incremental_read_stays_on_records(pg_config, session, tenant):
    conn = _cursor_table(pg_config, "integer", ["1", "2", "3"])
    conn.close()
    pipeline = _pipeline(
        session,
        tenant,
        pg_config,
        "by_batches",
        read_strategy=ReadStrategy.INCREMENTAL,
        read_config={"cursor_column": "c"},
        max_rows_per_run=2,
    )
    Counted.ways = []
    run = _run(session, pipeline)

    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert set(Counted.ways) == {"records"}
    assert run.records_extracted == 2


def test_an_incremental_read_and_its_highest_cursor_are_one_snapshot(pg_config):
    # A row committed between the two statements would be below a watermark it was never read under.
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE TABLE src.raw (id integer PRIMARY KEY, c integer)")
        cur.execute("INSERT INTO src.raw VALUES (1, 5), (2, 9), (3, NULL)")
        cur.execute(
            "CREATE VIEW src.things AS SELECT id, c, current_setting('transaction_isolation') AS held FROM src.raw"
        )
    conn.close()
    source = _source(pg_config)
    try:
        (following,) = source.extract_batches(
            "things", ["id", "held"], IncrementalRead(cursor_column="c", cursor_value=6)
        )
        highest = source.highest_cursor()
        (full,) = source.extract_batches("things", ["id", "held"])
        after_a_full_read = source.highest_cursor()
    finally:
        source.close()

    assert following.rows.to_pydict() == {"id": ["2", "3"], "held": ["repeatable read"] * 2}
    assert highest == 9
    assert set(full.rows.to_pydict()["held"]) == {"read committed"}
    assert after_a_full_read is None


def _source(pg_config, schema="src"):
    source = PostgresSource()
    source.connect({**pg_config, "schema": schema})
    return source


def test_a_view_whose_cast_fails_is_named_without_its_value(pg_config):
    # A view has no key the source can prove, so its runs check their keys row by row and go by
    # records: the read by batches is asked of the source itself.
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE TABLE src.raw (id integer PRIMARY KEY, n text)")
        cur.execute("INSERT INTO src.raw SELECT g, g::text FROM generate_series(1, 2000) g")
        cur.execute("UPDATE src.raw SET n = 'secret-value' WHERE id = 1500")
        cur.execute("CREATE VIEW src.things AS SELECT id, n::integer AS n FROM src.raw")
    conn.close()
    source = _source(pg_config)
    try:
        with pytest.raises(PipelineConfigError) as refused:
            list(source.extract_batches("things", ["id", "n"]))
        assert source.discover("things").columns == {"id": "integer", "n": "integer"}
    finally:
        source.close()

    assert "invalid text representation" in str(refused.value)
    assert "secret-value" not in str(refused.value)
    assert refused.value.__cause__ is None


def test_the_text_read_is_the_same_whatever_the_sessions_settings(pg_config):
    # A database or a role may set these for every session: left alone, a date came over as
    # 01/02/2024, which the destination reads as it pleases.
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA src")
        cur.execute(
            "CREATE TABLE src.things (id integer PRIMARY KEY, d date, s interval, f float8, b bytea, t timestamptz)"
        )
        cur.execute(
            "INSERT INTO src.things VALUES (1, '2024-02-01', '-1 mons +2 days', 0.1::float8 * 3, '\\x00ff', "
            "'2024-02-01 10:00:00+00')"
        )
    conn.close()
    source = _source(pg_config)
    try:
        with source._conn.cursor() as cur:
            cur.execute("SET DateStyle = 'SQL, DMY'; SET bytea_output = 'escape'; SET TimeZone = 'UTC'")
        source._conn.commit()
        (batch,) = source.extract_batches("things", ["id", "d", "s", "f", "b", "t"])
        with source._conn.cursor() as cur:
            cur.execute("SHOW DateStyle")
            after = cur.fetchone()[0]
    finally:
        source.close()

    assert batch.rows.to_pylist() == [
        {
            "id": "1",
            "d": "2024-02-01",
            "s": "-1 mons +2 days",
            "f": "0.30000000000000004",
            # A bytea column itself as hex whatever the session: SQL Server reads only that form.
            "b": "\\x00ff",
            "t": "2024-02-01 10:00:00+00",
        }
    ]
    # Only for the read's own transaction: the session is as it was.
    assert after == "SQL, DMY"


def test_a_read_left_early_ends_its_statement_and_its_thread(pg_config):
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE TABLE src.things (id integer PRIMARY KEY, body text)")
        cur.execute("INSERT INTO src.things SELECT g, repeat('x', 2000) FROM generate_series(1, 20000) g")
    conn.close()
    source = _source(pg_config)
    before = threading.active_count()
    try:
        batches = source.extract_batches("things", ["id", "body"])
        first = next(batches)
        batches.close()

        assert first.count > 0
        assert threading.active_count() == before
        # The connection is the source's to use again: nothing of the read is left on it.
        assert source.discover("things").columns == {"id": "integer", "body": "text"}
    finally:
        source.close()


def test_a_cancel_from_another_thread_ends_the_read(pg_config):
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE TABLE src.things (id integer PRIMARY KEY)")
        cur.execute("INSERT INTO src.things VALUES (1)")
        cur.execute("CREATE VIEW src.slow AS SELECT id, pg_sleep(30)::text AS waited FROM src.things")
    conn.close()
    source = _source(pg_config)
    try:
        threading.Timer(0.5, source.cancel).start()
        started = datetime.now(timezone.utc)
        with pytest.raises(psycopg2.errors.QueryCanceled):
            list(source.extract_batches("slow", ["id", "waited"]))
        assert (datetime.now(timezone.utc) - started).total_seconds() < 10
    finally:
        source.close()


def test_what_the_statement_raises_is_raised_where_the_rows_are_read(pg_config):
    conn = psycopg2.connect(**pg_config)
    try:
        with pytest.raises(psycopg2.errors.UndefinedTable):
            list(_copied_out(conn, "COPY (SELECT 1 FROM no_such_table) TO STDOUT"))
    finally:
        conn.close()


def test_copy_text_is_read_as_the_values_it_stands_for():
    lines = b"1\\t\\\\N\\ta\\\\tb\\n2\\t\\\\\\\\N\\t\\n3\\tNULL\\tback\\\\\\\\slash\\\\nline\\\\\\\\n\\n"
    table = _text_table(lines.decode("unicode_escape").encode(), ["id", "a", "b"])

    assert table.schema.types == [pa.string()] * 3
    assert table.to_pydict() == {
        "id": ["1", "2", "3"],
        "a": [None, "\\N", "NULL"],
        "b": ["a\tb", "", "back\\slash\nline\\n"],
    }


def test_a_byte_order_mark_that_starts_a_batch_is_kept():
    # Arrow's reader takes it for a file's own and dropped it from the first value.
    lines = "\ufeffa\t1\n\ufeffb\t2\n".encode()
    assert _text_table(lines, ["a", "b"]).to_pydict() == {"a": ["\ufeffa", "\ufeffb"], "b": ["1", "2"]}
    assert _text_table("\ufeff\n".encode(), ["a"]).to_pydict() == {"a": ["\ufeff"]}


def test_a_value_the_staging_column_refuses_is_named_by_column(pg_config):
    conn = _connect(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA dst")
    conn.close()
    from ferryman.connectors.base import SourceSchema

    destination = PostgresDestination()
    destination.connect({**pg_config, "schema": "dst"})
    try:
        schema = SourceSchema(stream="things", columns={"id": "integer", "n": "integer"}, not_null={"id"})
        destination.prepare_staging_table("_dr_staging_x", "things", schema, ["id"], type_change=TypeChangePolicy.STOP)
        batch = Batch(
            "things", pa.table({"id": ["1", "2"], "n": ["5", "secret-value"]}), datetime.now(timezone.utc), "postgres"
        )
        with pytest.raises(PipelineConfigError) as refused:
            destination.write_batch("_dr_staging_x", batch)
    finally:
        destination.close()

    assert str(refused.value) == "A value of column n doesn't fit the destination column's type, integer."
    assert refused.value.__cause__ is None
    # Nor the context, which an error raised instead of this one would print.
    assert refused.value.__context__ is None


def test_an_empty_batch_writes_nothing():
    destination = PostgresDestination()
    destination._conn = MagicMock()
    destination.write_batch(
        "_dr_staging_x",
        Batch("things", pa.table({"id": pa.array([], pa.string())}), datetime.now(timezone.utc), "postgres"),
    )

    destination._conn.cursor.assert_not_called()
