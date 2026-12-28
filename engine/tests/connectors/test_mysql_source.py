import ssl
import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import pytest

from ferryman.connectors.base import JsonText, ServerText
from ferryman.connectors.endpoints import Endpoint
from ferryman.connectors.sources import mysql
from ferryman.connectors.sources.mysql import MySqlSource, _Column, _mysql_to_pg_type, _replaced, _truncated
from ferryman.enums import Operation, ReadStrategy
from ferryman.errors import PipelineConfigError
from tests.reads import read_of


def _run(config, *statements, database=True):
    import pymysql

    settings = config if database else {k: v for k, v in config.items() if k != "database"}
    conn = pymysql.connect(**settings, autocommit=True)
    try:
        with conn.cursor() as cur:
            for sql, *params in statements:
                cur.execute(sql, params or None)
            return cur.fetchall()
    finally:
        conn.close()


def _source(config) -> MySqlSource:
    src = MySqlSource()
    src.connect(config)
    return src


def _read(config, stream, state=None):
    src = _source(config)
    try:
        return list(src.extract(stream, read_of(state)))
    finally:
        src.close()


class _Cdc:
    # One pipeline's change reads, run after run, as the executor hands the checkpoint on.
    def __init__(self, config, stream, key=("id",)):
        self.config, self.stream = config, stream
        self.state = {"slot": f"dr_slot_{uuid.uuid4().hex}", "checkpoint": None, "key_columns": list(key)}
        self.full = False

    def run(self):
        src = _source(self.config)
        try:
            records = list(src.extract(self.stream, read_of(self.state)))
            self.full = src.extracted_full_snapshot()
            self.state["checkpoint"] = src.checkpoint()
            return records
        finally:
            src.close()


# --- without a server ---


def test_source_is_registered_with_its_strategies():
    assert MySqlSource.name == "mysql"
    assert MySqlSource.supported_strategies == [ReadStrategy.FULL_LOAD, ReadStrategy.INCREMENTAL, ReadStrategy.CDC]


@pytest.mark.parametrize(
    "data_type, column_type, char_len, precision, scale, canonical",
    [
        ("tinyint", "tinyint(1)", None, 3, 0, "smallint"),
        ("tinyint", "tinyint unsigned", None, 3, 0, "smallint"),
        ("smallint", "smallint unsigned", None, 5, 0, "integer"),
        ("mediumint", "mediumint unsigned", None, 7, 0, "integer"),
        ("int", "int", None, 10, 0, "integer"),
        ("int", "int unsigned", None, 10, 0, "bigint"),
        ("bigint", "bigint", None, 19, 0, "bigint"),
        # Past bigint: 18446744073709551615 needs twenty digits.
        ("bigint", "bigint unsigned", None, 20, 0, "numeric(20,0)"),
        ("decimal", "decimal(12,2)", None, 12, 2, "numeric(12,2)"),
        ("float", "float", None, 12, None, "real"),
        ("double", "double", None, 22, None, "double precision"),
        ("varchar", "varchar(20)", 20, None, None, "character varying(20)"),
        # Not character(5): MySQL reads a char without its padding.
        ("char", "char(5)", 5, None, None, "character varying(5)"),
        ("longtext", "longtext", 4294967295, None, None, "text"),
        ("enum", "enum('x','y')", 1, None, None, "text"),
        ("set", "set('p','q')", 3, None, None, "text"),
        ("json", "json", None, None, None, "jsonb"),
        ("date", "date", None, None, None, "date"),
        ("datetime", "datetime(3)", None, None, None, "timestamp without time zone"),
        ("timestamp", "timestamp(6)", None, None, None, "timestamp with time zone"),
        ("time", "time", None, None, None, "time without time zone"),
        ("year", "year", None, None, None, "smallint"),
        ("bit", "bit(10)", None, 10, None, "bytea"),
        ("varbinary", "varbinary(16)", 16, None, None, "bytea"),
        ("geometry", "geometry", None, None, None, "bytea"),
        ("uuid", "uuid", None, None, None, "uuid"),
        ("somethingnew", "somethingnew", None, None, None, "text"),
    ],
)
def test_each_mysql_type_has_a_canonical_type(data_type, column_type, char_len, precision, scale, canonical):
    assert _mysql_to_pg_type(data_type, column_type, char_len, precision, scale) == canonical


@pytest.mark.parametrize(
    "query, expected",
    [
        ("TRUNCATE TABLE orders", ("app", "orders")),
        ("truncate orders", ("app", "orders")),
        ("TRUNCATE TABLE `other`.`orders`", ("other", "orders")),
        ("TRUNCATE TABLE `od``d . name`;", ("app", "od`d . name")),
        ("truncate table app . orders ", ("app", "orders")),
        ("DROP TABLE orders", None),
        ("TRUNCATE TABLE orders PARTITION (p0)", None),
        ("/* TRUNCATE TABLE orders */ SELECT 1", None),
        ("TRUNCATE /* maintenance */ TABLE orders -- nightly", ("app", "orders")),
        ("# first\nTRUNCATE/**/orders /* done */;", ("app", "orders")),
        ("TRUNCATE /*!50000 TABLE */ orders", ("app", "orders")),
        ("TRUNCATE TABLE `a/*b*/`.`c -- d`", ("a/*b*/", "c -- d")),
        ("TRUNCATE TABLE orders -- TRUNCATE TABLE other", ("app", "orders")),
        ("SELECT 1 /* x */ -- TRUNCATE TABLE orders", None),
        ("TRUNCATE TABLE orders WAIT 5", ("app", "orders")),
        ("TRUNCATE TABLE orders NOWAIT", ("app", "orders")),
        ('TRUNCATE TABLE "orders"', ("app", "orders")),
        ('TRUNCATE TABLE "o""d"."a -- b"', ('o"d', "a -- b")),
    ],
)
def test_only_a_truncate_names_the_table_it_empties(query, expected):
    assert _truncated(query, "app") == expected


@pytest.mark.parametrize(
    "query, expected",
    [
        ("RENAME TABLE orders TO old, `new` TO orders", {("app", "orders"), ("app", "old"), ("app", "new")}),
        ("ALTER TABLE x.orders RENAME TO y.orders", {("x", "orders"), ("y", "orders")}),
        ("ALTER TABLE orders RENAME old", {("app", "orders"), ("app", "old")}),
        ("ALTER TABLE orders DROP PARTITION p0", {("app", "orders")}),
        ("alter table orders truncate partition p0", {("app", "orders")}),
        ("ALTER TABLE orders IMPORT TABLESPACE", {("app", "orders")}),
        ("ALTER TABLE orders IMPORT PARTITION p0, p1 TABLESPACE", {("app", "orders")}),
        ("ALTER TABLE orders EXCHANGE PARTITION p0 WITH TABLE archive", {("app", "orders"), ("app", "archive")}),
        ("DROP TABLE IF EXISTS `orders`, `x`.`y` /* generated by server */", {("app", "orders"), ("x", "y")}),
        ("CREATE OR REPLACE TABLE orders (id int)", {("app", "orders")}),
        ("DROP DATABASE shop", {(None, "shop")}),
        ("ALTER TABLE orders ADD COLUMN note text DEFAULT 'DROP PARTITION'", set()),
        ("ALTER TABLE orders RENAME COLUMN a TO b", set()),
        ("ALTER TABLE orders RENAME INDEX a TO b", set()),
        ("CREATE TABLE orders (id int)", set()),
        ("DROP INDEX x ON orders", set()),
        ("TRUNCATE TABLE orders", set()),
    ],
)
def test_a_statement_that_changes_rows_without_logging_them_names_its_tables(query, expected):
    named = _replaced(query, "app")
    assert expected <= named and (expected or not named)


def _column(data_type, column_type=None, char_len=None):
    return _Column("c", data_type, column_type or data_type, char_len, None, None, True)


@pytest.mark.parametrize(
    "column, stored, bound",
    [
        (_column("int"), 7, 7),
        (_column("int"), "7", Decimal("7")),
        (_column("decimal"), "12.50", Decimal("12.50")),
        (_column("date"), "2026-01-02", date(2026, 1, 2)),
        (_column("datetime"), "2026-01-02T03:04:05.123456", datetime(2026, 1, 2, 3, 4, 5, 123456)),
        # A TIMESTAMP's watermark is stored with its offset; the session reads and compares in UTC.
        (_column("timestamp"), "2026-01-02T05:04:05+02:00", datetime(2026, 1, 2, 3, 4, 5)),
        (_column("time"), "03:04:05", "03:04:05"),
        (_column("varbinary"), "\\x00ff", b"\x00\xff"),
        (_column("varchar"), "abc", "abc"),
    ],
)
def test_a_watermark_is_bound_as_a_value_of_its_column(column, stored, bound):
    assert column.mark(stored) == bound


@pytest.mark.parametrize(
    "column, stored",
    [
        (_column("int"), "SECRET-1"),
        (_column("int"), True),
        (_column("decimal"), "1e"),
        (_column("date"), "SECRET-1"),
        (_column("datetime"), "SECRET-1"),
        (_column("time"), "SECRET-1"),
        (_column("varbinary"), "SECRET-1"),
        (_column("varchar"), 7),
    ],
)
def test_a_watermark_its_column_cant_take_is_refused(column, stored):
    with pytest.raises(ValueError):
        column.mark(stored)


def test_a_time_past_a_day_keeps_the_servers_text():
    assert mysql._clock_value(timedelta(hours=3, minutes=4, seconds=5)) == time(3, 4, 5)
    late = mysql._clock_value(timedelta(hours=838, minutes=59, seconds=59))
    assert isinstance(late, ServerText) and late == "838:59:59"
    assert mysql._clock_value(-timedelta(hours=1, microseconds=500)) == "-01:00:00.000500"


def test_two_pipelines_read_the_log_under_two_ids():
    a, b = (MySqlSource._server_id(f"dr_slot_{uuid.uuid4().hex}") for _ in range(2))
    assert a != b and all(0x80000000 <= i <= 0xFFFFFFFF for i in (a, b))


@pytest.mark.parametrize(
    "mode, verify, hostname",
    [
        ("required", ssl.CERT_NONE, False),
        ("verify-ca", ssl.CERT_REQUIRED, False),
        ("verify-identity", ssl.CERT_REQUIRED, True),
    ],
)
def test_an_ssl_mode_sets_what_is_verified(mode, verify, hostname):
    src = MySqlSource()
    src._config = {"sslmode": mode}
    context = src._ssl_context()
    assert (context.verify_mode, context.check_hostname) == (verify, hostname)


@pytest.mark.parametrize("mode", [None, "preferred", "disabled"])
def test_no_context_is_made_where_nothing_is_verified(mode):
    src = MySqlSource()
    src._config = {"sslmode": mode} if mode else {}
    assert src._ssl_context() is None


# --- against MySQL ---


def test_a_connection_goes_to_the_checked_address_not_the_name(mysql_config, mocker):
    # The name resolves nowhere: only the address check_endpoint returned can have answered.
    address = mysql_config["host"]
    check = mocker.patch.object(
        mysql, "check_endpoint", return_value=Endpoint(address="127.0.0.1", control_plane=False)
    )
    src = _source({**mysql_config, "host": "db.invalid"} if address in ("localhost", "127.0.0.1") else mysql_config)
    try:
        assert src.list_streams() == []
    finally:
        src.close()
    check.assert_called_once()


def test_a_refused_sign_in_is_a_configuration_error_without_the_password(mysql_config):
    secret = "-".join(["WRONG", "4713"])
    with pytest.raises(PipelineConfigError) as refused:
        _source({**mysql_config, "password": secret})
    assert secret not in str(refused.value) and refused.value.__cause__ is None


def test_discover_names_columns_key_and_nulls(mysql_config):
    _run(
        mysql_config,
        (
            "CREATE TABLE orders (id int, line int, note varchar(20) NOT NULL, hidden int INVISIBLE, PRIMARY KEY (line, id))",
        ),
    )
    src = _source(mysql_config)
    try:
        schema = src.discover("orders")
        missing = src.discover("nothing")
        # A dot is part of the name: this names no table here.
        qualified = src.discover(f"{mysql_config['database']}.orders")
    finally:
        src.close()
    assert schema.columns == {
        "id": "integer",
        "line": "integer",
        "note": "character varying(20)",
        "hidden": "integer",
    }
    assert schema.primary_key == ["line", "id"]
    assert schema.not_null == {"id", "line", "note"}
    assert missing.columns == {} and qualified.columns == {}


def test_a_read_copies_an_invisible_column_and_only_the_chosen_ones(mysql_config):
    _run(
        mysql_config,
        ("CREATE TABLE t (id int PRIMARY KEY, name varchar(20), hidden int INVISIBLE)",),
        ("INSERT INTO t (id, name, hidden) VALUES (1, 'a', 7)",),
    )
    assert [r.data for r in _read(mysql_config, "t")] == [{"id": 1, "name": "a", "hidden": 7}]
    src = _source(mysql_config)
    src.copied_columns = ["id", "hidden"]
    try:
        assert [r.data for r in src.extract("t", None)] == [{"id": 1, "hidden": 7}]
    finally:
        src.close()


def test_the_database_is_the_namespace(mysql_config):
    _run(mysql_config, ("CREATE TABLE t (id int PRIMARY KEY)",), ("CREATE VIEW v AS SELECT id FROM t",))
    unset = {k: v for k, v in mysql_config.items() if k != "database"}
    src = _source(unset)
    try:
        assert mysql_config["database"] in src.list_namespaces()
        assert "mysql" not in src.list_namespaces()
        assert src.list_streams() == []
        with pytest.raises(PipelineConfigError, match="No database is set"):
            src.discover("t")
    finally:
        src.close()
    src = _source(mysql_config)
    try:
        assert src.list_streams() == ["t", "v"]
    finally:
        src.close()


def test_values_python_cant_hold_keep_the_servers_text(mysql_config):
    _run(
        mysql_config,
        ("SET SESSION sql_mode = ''",),
        ("CREATE TABLE t (id int PRIMARY KEY, born date, at datetime, span time)",),
        ("INSERT INTO t VALUES (1, '0000-00-00', '0000-00-00 00:00:00', '-838:59:59')",),
    )
    [record] = _read(mysql_config, "t")
    assert all(isinstance(record.data[c], ServerText) for c in ("born", "at", "span")), record.data
    assert record.data["span"] == "-838:59:59"


def test_a_timestamp_is_read_in_utc_whatever_the_servers_zone(mysql_config):
    _run(
        mysql_config,
        ("SET SESSION time_zone = '+05:00'",),
        ("CREATE TABLE t (id int PRIMARY KEY, at timestamp NULL, local datetime)",),
        ("INSERT INTO t VALUES (1, '2026-01-02 08:00:00', '2026-01-02 08:00:00')",),
    )
    [record] = _read(mysql_config, "t")
    assert record.data["at"] == datetime(2026, 1, 2, 3, 0, tzinfo=timezone.utc)
    assert record.data["local"] == datetime(2026, 1, 2, 8, 0)


def test_an_incremental_read_follows_a_timestamp_watermark(mysql_config):
    _run(
        mysql_config,
        ("CREATE TABLE t (id int PRIMARY KEY, at timestamp(6) NULL)",),
        ("SET SESSION time_zone = '+00:00'",),
        ("INSERT INTO t VALUES (1, '2026-01-02 03:00:00'), (2, '2026-01-02 04:00:00.5'), (3, NULL)",),
    )
    state = {"cursor_column": "at", "cursor_value": "2026-01-02T04:00:00.500000+00:00"}
    assert sorted(r.data["id"] for r in _read(mysql_config, "t", {**state, "inclusive": True})) == [2, 3]
    assert sorted(r.data["id"] for r in _read(mysql_config, "t", state)) == [3]


def test_a_capped_read_takes_null_cursors_first_then_each_row_once(mysql_config):
    _run(
        mysql_config,
        ("CREATE TABLE t (id int PRIMARY KEY, seq int)",),
        ("INSERT INTO t VALUES (1, 5), (2, NULL), (3, 5), (4, NULL), (5, 6), (6, NULL), (7, 4)",),
    )
    src = _source(mysql_config)
    read, resume = [], None
    try:
        for _ in range(6):
            state = {"cursor_column": "seq", "key_columns": ["id"], "row_limit": 2, "resume": resume}
            read.append([r.data["id"] for r in src.extract("t", read_of(state))])
            resume = src.resume_position()
            if resume is None:
                break
    finally:
        src.close()
    assert read == [[2, 4], [6, 7], [1, 3], [5]]


def test_a_capped_read_past_its_nulls_keeps_to_the_watermark(mysql_config):
    _run(
        mysql_config,
        ("CREATE TABLE t (id int PRIMARY KEY, seq int)",),
        ("INSERT INTO t VALUES (1, 1), (2, NULL), (3, NULL), (4, 7), (5, 8)",),
    )
    state = {
        "cursor_column": "seq",
        "cursor_value": 7,
        "inclusive": True,
        "key_columns": ["id"],
        "row_limit": 10,
        "resume": {"cursor": None, "key": [2]},
    }
    assert [r.data["id"] for r in _read(mysql_config, "t", state)] == [3, 4, 5]


def test_a_unique_key_is_proven_only_by_an_index_on_columns(mysql_config):
    _run(
        mysql_config,
        ("CREATE TABLE t (id int PRIMARY KEY, a int, b int, c int, UNIQUE (a, b), UNIQUE ((c + 1)))",),
        ("CREATE VIEW v AS SELECT * FROM t",),
    )
    src = _source(mysql_config)
    try:
        assert src.has_unique_key("t", ["id"]) is True
        assert src.has_unique_key("t", ["a", "b", "c"]) is True
        assert src.has_unique_key("t", ["a"]) is False
        assert src.has_unique_key("t", ["c"]) is False
        assert src.has_unique_key("v", ["id"]) is None
        # Each key in its own column order, the primary key first; the expression index is no key.
        assert src.unique_keys("t") == [["id"], ["a", "b"]]
        assert src.unique_keys("v") is None
        assert src.unique_keys("missing") is None
        assert src.replica_identity_columns("t") == {"id", "a", "b", "c"}
        assert src.replica_identity_columns("v") is None
    finally:
        src.close()


def test_access_checks_say_what_was_and_was_not_asked(mysql_config):
    def outcomes(config):
        src = _source(config)
        try:
            return [(c.outcome, c.check) for c in src.access_checks()]
        finally:
            src.close()

    name = mysql_config["database"]
    assert outcomes(mysql_config) == [
        ("passed", f"May use database {name}"),
        ("not_checked", f"May read the tables in database {name}"),
    ]
    assert outcomes({k: v for k, v in mysql_config.items() if k != "database"}) == [
        ("not_checked", "May use its database")
    ]
    src = _source({k: v for k, v in mysql_config.items() if k != "database"})
    src._database = "nowhere"
    try:
        missing, then = src.access_checks()
    finally:
        src.close()
    assert (missing.outcome, then.outcome) == ("failed", "not_checked")
    assert missing.fix == "GRANT SELECT ON `nowhere`.* TO 'root'@'%';"


# --- the binary log ---

_EVERY_TYPE = (
    "CREATE TABLE t (id int PRIMARY KEY, name varchar(20), amount decimal(12,2), ratio double, flag tinyint(1), "
    "bits bit(10), born date, at timestamp(6) NULL, local datetime(3), doc json, bin varbinary(16), tm time(6), "
    "kind enum('x', 'y'), tags set('p', 'q', 'r'), yr year, huge bigint unsigned, body text, pic blob, "
    "small tinyint unsigned, code char(5), fixed binary(4), span time)"
)
_ONE_ROW = (
    "INSERT INTO t VALUES (1, 'a', 12.50, 0.25, 1, b'101', '2026-01-02', '2026-01-02 03:04:05.123456', "
    "'2026-01-02 03:04:05.123', '{\"a\": 1.0, \"bb\": [1, \"é\", null]}', x'00ff', '03:04:05.123456', 'y', 'r,p', "
    "2026, 18446744073709551615, 'hello', x'0102', 255, 'ab', x'01', '-30:00:00')"
)


def test_a_change_carries_each_value_as_a_snapshot_reads_it(mysql_config):
    # An update of one column logs the whole row: every other value must come out of the log as
    # the query read it, in value and in type, or an unchanged row is written again as changed.
    _run(mysql_config, (_EVERY_TYPE,), (_ONE_ROW,))
    cdc = _Cdc(mysql_config, "t")
    [snapshot] = cdc.run()
    assert cdc.full and snapshot.operation == Operation.INSERT
    _run(mysql_config, ("UPDATE t SET name = 'b' WHERE id = 1",))
    [change] = cdc.run()
    assert not cdc.full and change.operation == Operation.UPDATE
    assert change.data.pop("name") == "b" and snapshot.data.pop("name") == "a"
    assert change.data == snapshot.data
    assert {k: type(v) for k, v in change.data.items()} == {k: type(v) for k, v in snapshot.data.items()}
    assert isinstance(snapshot.data["doc"], JsonText) and isinstance(snapshot.data["span"], ServerText)
    assert snapshot.data["tags"] == "p,r" and snapshot.data["fixed"] == b"\x01\x00\x00\x00"
    assert snapshot.data["huge"] == Decimal("18446744073709551615")


def test_a_change_carries_the_values_the_logs_reader_gets_wrong(mysql_config):
    # What the reader decodes as another value than the one stored: an exact number in a JSON
    # document, a YEAR of zero, a SET with no member, and a column it could take for an unnamed one.
    _run(
        mysql_config,
        (
            "CREATE TABLE t (id int PRIMARY KEY, name varchar(20), doc json, yr year, tags set('p', 'q') NOT NULL, "
            "UNKNOWN_COL_STATUS int)",
        ),
        (
            "INSERT INTO t VALUES (1, 'a', JSON_OBJECT('n', CAST('9007199254740993.01' AS DECIMAL(20,2)), "
            "'big', 9007199254740993), 0, '', 7)",
        ),
    )
    cdc = _Cdc(mysql_config, "t")
    [snapshot] = cdc.run()
    _run(mysql_config, ("UPDATE t SET name = 'b' WHERE id = 1",))
    [change] = cdc.run()
    assert change.data.pop("name") == "b" and snapshot.data.pop("name") == "a"
    assert change.data == snapshot.data
    assert "9007199254740993.01" in change.data["doc"] and change.data["yr"] == 0 and change.data["tags"] == ""
    assert change.data["UNKNOWN_COL_STATUS"] == 7


def test_a_change_with_a_date_the_reader_cant_give_is_a_configuration_error(mysql_config):
    _run(
        mysql_config,
        ("SET SESSION sql_mode = ''",),
        ("CREATE TABLE t (id int PRIMARY KEY, born date)",),
    )
    cdc = _Cdc(mysql_config, "t")
    cdc.run()
    _run(mysql_config, ("SET SESSION sql_mode = ''",), ("INSERT INTO t VALUES (1, '0000-00-00')",))
    with pytest.raises(PipelineConfigError, match="in born the binary log's reader can't read"):
        cdc.run()


def test_a_compressed_transaction_is_a_configuration_error_not_a_skipped_one(mysql_config):
    _run(mysql_config, ("CREATE TABLE t (id int PRIMARY KEY, name varchar(20))",))
    cdc = _Cdc(mysql_config, "t")
    cdc.run()
    _run(
        mysql_config,
        ("SET SESSION binlog_transaction_compression = ON",),
        ("INSERT INTO t VALUES (1, 'a')",),
    )
    _run(mysql_config, ("INSERT INTO t VALUES (2, 'b')",))
    place = cdc.state["checkpoint"]
    with pytest.raises(PipelineConfigError, match="compressed changes"):
        cdc.run()
    assert cdc.state["checkpoint"] == place
    src = _source(mysql_config)
    try:
        try:
            _run(mysql_config, ("SET GLOBAL binlog_transaction_compression = ON",))
            [problem] = src.cdc_prerequisite_problems("t")
        finally:
            _run(mysql_config, ("SET GLOBAL binlog_transaction_compression = OFF",))
    finally:
        src.close()
    assert "binlog_transaction_compression is on" in problem


def test_a_place_past_its_files_end_means_the_whole_table_again(mysql_config):
    # After a log reset the files start again under the same names, shorter than the place saved.
    _run(mysql_config, ("CREATE TABLE t (id int PRIMARY KEY)",), ("INSERT INTO t VALUES (1)",))
    cdc = _Cdc(mysql_config, "t")
    cdc.run()
    cdc.state["checkpoint"] = {**cdc.state["checkpoint"], "pos": 10**12}
    assert [r.data for r in cdc.run()] == [{"id": 1}] and cdc.full


def test_a_change_in_an_xa_transaction_is_a_configuration_error(mysql_config):
    _run(mysql_config, ("CREATE TABLE t (id int PRIMARY KEY)",), ("CREATE TABLE other (id int PRIMARY KEY)",))
    cdc = _Cdc(mysql_config, "t")
    cdc.run()
    _run(
        mysql_config,
        ("XA START 'elsewhere'",),
        ("INSERT INTO other VALUES (1)",),
        ("XA END 'elsewhere'",),
        ("XA PREPARE 'elsewhere'",),
        ("XA ROLLBACK 'elsewhere'",),
    )
    _run(mysql_config, ("INSERT INTO t VALUES (1)",))
    # Another table's XA transaction is none of this pipeline's.
    assert [r.data for r in cdc.run()] == [{"id": 1}]
    place = cdc.state["checkpoint"]
    _run(
        mysql_config,
        ("XA START 'here'",),
        ("INSERT INTO t VALUES (2)",),
        ("XA END 'here'",),
        ("XA PREPARE 'here'",),
        ("XA ROLLBACK 'here'",),
    )
    with pytest.raises(PipelineConfigError, match="XA transaction"):
        cdc.run()
    assert cdc.state["checkpoint"] == place


def test_a_change_logged_as_a_statement_is_a_configuration_error(mysql_config):
    _run(mysql_config, ("CREATE TABLE t (id int PRIMARY KEY)",), ("CREATE TABLE other (id int PRIMARY KEY)",))
    cdc = _Cdc(mysql_config, "t")
    cdc.run()
    _run(mysql_config, ("SET SESSION binlog_format = 'STATEMENT'",), ("INSERT INTO other VALUES (1)",))
    assert cdc.run() == []
    _run(mysql_config, ("SET SESSION binlog_format = 'STATEMENT'",), ("INSERT /* x */ INTO t VALUES (1)",))
    with pytest.raises(PipelineConfigError, match="logged as a statement"):
        cdc.run()


def test_a_with_statement_logged_for_the_table_is_a_configuration_error(mysql_config):
    _run(mysql_config, ("CREATE TABLE t (id int PRIMARY KEY)",), ("INSERT INTO t VALUES (1)",))
    cdc = _Cdc(mysql_config, "t")
    cdc.run()
    place = cdc.state["checkpoint"]
    _run(
        mysql_config,
        ("SET SESSION binlog_format = 'STATEMENT'",),
        ("WITH gone AS (SELECT 1 AS n) DELETE FROM t WHERE id IN (SELECT n FROM gone)",),
    )
    with pytest.raises(PipelineConfigError, match="logged as a statement"):
        cdc.run()
    assert cdc.state["checkpoint"] == place


def test_a_load_logged_as_a_statement_is_a_configuration_error(mysql_config, tmp_path):
    import pymysql

    _run(mysql_config, ("CREATE TABLE t (id int PRIMARY KEY)",), ("CREATE TABLE other (id int PRIMARY KEY)",))
    cdc = _Cdc(mysql_config, "t")
    cdc.run()
    rows = tmp_path / "rows.csv"
    rows.write_text("1\n2\n")

    def load(table):
        _run(mysql_config, ("SET GLOBAL local_infile = 1",))
        conn = pymysql.connect(**mysql_config, autocommit=True, local_infile=True)
        try:
            with conn.cursor() as cur:
                cur.execute("SET SESSION binlog_format = 'STATEMENT'")
                cur.execute(f"LOAD DATA LOCAL INFILE '{rows}' INTO TABLE {table}")
        finally:
            conn.close()

    load("other")
    assert cdc.run() == []
    place = cdc.state["checkpoint"]
    load("t")
    with pytest.raises(PipelineConfigError, match="logged as a statement"):
        cdc.run()
    assert cdc.state["checkpoint"] == place


def test_an_update_with_json_logged_in_part_is_a_configuration_error(mysql_config):
    # The session's own setting, after the server's has been checked: the reader hands such an
    # update over as another event than an update's.
    _run(
        mysql_config,
        ("CREATE TABLE t (id int PRIMARY KEY, name varchar(20), doc json)",),
        ('INSERT INTO t VALUES (1, \'a\', \'{"a": 1, "b": "long enough to be worth a partial update"}\')',),
    )
    cdc = _Cdc(mysql_config, "t")
    cdc.run()
    place = cdc.state["checkpoint"]
    _run(
        mysql_config,
        ("SET SESSION binlog_row_value_options = 'PARTIAL_JSON'",),
        ("UPDATE t SET name = 'b', doc = JSON_SET(doc, '$.a', 2) WHERE id = 1",),
    )
    with pytest.raises(PipelineConfigError, match="logged in part"):
        cdc.run()
    assert cdc.state["checkpoint"] == place


def test_a_run_never_stops_inside_a_transaction(mysql_config, mocker):
    # Out of time at once: each run still ends only between transactions, so one is read whole and
    # an XA transaction's rows are never met by a run that didn't see it open.
    _run(mysql_config, ("CREATE TABLE t (id int PRIMARY KEY)",))
    cdc = _Cdc(mysql_config, "t")
    cdc.run()
    mocker.patch.object(mysql, "_CDC_DRAIN_TIMEOUT", 0)
    _run(
        mysql_config,
        ("BEGIN",),
        ("INSERT INTO t VALUES (1)",),
        ("SAVEPOINT half",),
        ("INSERT INTO t VALUES (2)",),
        ("COMMIT",),
    )
    assert [r.data["id"] for r in cdc.run()] == [1, 2]
    _run(
        mysql_config,
        ("XA START 'held'",),
        ("INSERT INTO t VALUES (3)",),
        ("XA END 'held'",),
        ("XA PREPARE 'held'",),
        ("XA ROLLBACK 'held'",),
    )
    with pytest.raises(PipelineConfigError, match="XA transaction"):
        for _ in range(4):
            assert cdc.run() == []


def test_a_capped_read_orders_an_enum_as_it_compares_it(mysql_config):
    # MySQL sorts an ENUM by its members' numbers: read in that order and resumed by text, 'a' was never read.
    _run(
        mysql_config,
        ("CREATE TABLE t (kind enum('z', 'a') NOT NULL, at int NOT NULL, PRIMARY KEY (kind))",),
        ("INSERT INTO t VALUES ('z', 1), ('a', 1)",),
    )
    state = {"cursor_column": "at", "key_columns": ["kind"], "row_limit": 1, "inclusive": True}
    seen, resume = [], None
    for _ in range(3):
        src = _source(mysql_config)
        try:
            seen += [r.data["kind"] for r in src.extract("t", read_of({**state, "resume": resume}))]
            resume = src.resume_position()
        finally:
            src.close()
        if resume is None:
            break
    assert seen == ["a", "z"]


def test_a_server_that_never_greets_fails_the_connect_in_bounded_time(mocker):
    import socket

    import pymysql

    listener = socket.create_server(("127.0.0.1", 0))
    mocker.patch.object(mysql, "CONNECT_TIMEOUT_SECONDS", 0.5)
    mocker.patch.object(mysql, "check_endpoint", return_value=Endpoint(address="127.0.0.1", control_plane=False))
    try:
        with pytest.raises(pymysql.err.OperationalError):
            _source({"host": "db.invalid", "port": listener.getsockname()[1], "user": "u", "sslmode": "disabled"})
    finally:
        listener.close()


def test_a_signed_in_connection_waits_for_a_slow_query(mysql_config, mocker):
    mocker.patch.object(mysql, "CONNECT_TIMEOUT_SECONDS", 1)
    src = _source(mysql_config)
    try:
        assert src._query("SELECT SLEEP(2)") == [(0,)]
    finally:
        src.close()


def test_changes_arrive_in_order_with_deletes_key_changes_and_truncates(mysql_config):
    _run(mysql_config, ("CREATE TABLE t (id int PRIMARY KEY, name varchar(20))",), ("INSERT INTO t VALUES (1, 'a')",))
    cdc = _Cdc(mysql_config, "t")
    assert [r.data for r in cdc.run()] == [{"id": 1, "name": "a"}]
    first = cdc.state["checkpoint"]
    _run(
        mysql_config,
        ("CREATE TABLE other (id int PRIMARY KEY)",),
        ("INSERT INTO other VALUES (1)",),
        ("INSERT INTO t VALUES (2, 'b')",),
        ("UPDATE t SET id = 3 WHERE id = 1",),
        ("DELETE FROM t WHERE id = 2",),
        (f"TRUNCATE TABLE `{mysql_config['database']}`.`t`",),
        ("TRUNCATE TABLE other",),
        ("INSERT INTO t VALUES (9, 'z')",),
    )
    assert [(r.operation, r.data) for r in cdc.run()] == [
        (Operation.INSERT, {"id": 2, "name": "b"}),
        (Operation.DELETE, {"id": 1, "name": "a"}),
        (Operation.UPDATE, {"id": 3, "name": "a"}),
        (Operation.DELETE, {"id": 2, "name": "b"}),
        (Operation.TRUNCATE, {}),
        (Operation.INSERT, {"id": 9, "name": "z"}),
    ]
    assert not cdc.full
    reached = cdc.state["checkpoint"]
    assert reached["file"] == first["file"] and reached["pos"] > first["pos"] and reached["server"] == first["server"]
    # Nothing new: no read of the log at all, and the place stays.
    assert cdc.run() == [] and cdc.state["checkpoint"] == reached


def test_a_transaction_is_read_whole_and_one_rolled_back_not_at_all(mysql_config):
    import pymysql

    _run(mysql_config, ("CREATE TABLE t (id int PRIMARY KEY, name varchar(20))",))
    cdc = _Cdc(mysql_config, "t")
    assert cdc.run() == []
    conn = pymysql.connect(**mysql_config)
    with conn.cursor() as cur:
        cur.execute("INSERT INTO t VALUES (1, 'a')")
        cur.execute("INSERT INTO t VALUES (2, 'b')")
    conn.commit()
    with conn.cursor() as cur:
        cur.execute("INSERT INTO t VALUES (3, 'c')")
    conn.rollback()
    conn.close()
    assert [r.data["id"] for r in cdc.run()] == [1, 2]


@pytest.mark.parametrize(
    "lost",
    [
        lambda cp: {**cp, "file": "binlog.999999", "pos": 4},
        lambda cp: {**cp, "server": "another-server"},
        lambda cp: {"lsn": 12345},
    ],
    ids=["purged", "another server", "not a position"],
)
def test_a_place_the_log_no_longer_holds_means_the_whole_table_again(mysql_config, lost):
    _run(mysql_config, ("CREATE TABLE t (id int PRIMARY KEY)",), ("INSERT INTO t VALUES (1), (2)",))
    cdc = _Cdc(mysql_config, "t")
    cdc.run()
    cdc.state["checkpoint"] = lost(cdc.state["checkpoint"])
    assert sorted(r.data["id"] for r in cdc.run()) == [1, 2]
    assert cdc.full


def test_a_change_logged_without_column_names_is_a_configuration_error(mysql_config):
    _run(mysql_config, ("CREATE TABLE t (id int PRIMARY KEY, name varchar(20))",))
    cdc = _Cdc(mysql_config, "t")
    cdc.run()
    try:
        _run(mysql_config, ("SET GLOBAL binlog_row_metadata = 'MINIMAL'",))
        _run(mysql_config, ("INSERT INTO t VALUES (1, 'a')",))
    finally:
        _run(mysql_config, ("SET GLOBAL binlog_row_metadata = 'FULL'",))
    with pytest.raises(PipelineConfigError, match="binlog_row_metadata = FULL"):
        cdc.run()


def test_prerequisites_name_each_setting_and_grant_that_is_missing(mysql_config):
    name = mysql_config["database"]
    user = f"u_{uuid.uuid4().hex[:10]}"
    _run(
        mysql_config,
        ("CREATE TABLE t (id int PRIMARY KEY)",),
        ("CREATE VIEW v AS SELECT id FROM t",),
        (f"CREATE USER '{user}'@'%%' IDENTIFIED BY 'pw'",),
        (f"GRANT SELECT ON `{name}`.* TO '{user}'@'%%'",),
    )
    src = _source(mysql_config)
    try:
        assert src.cdc_prerequisite_problems("t") == []
        assert src.cdc_prerequisite_problems("v") == ["v is a view; CDC reads a table's changes"]
        try:
            _run(mysql_config, ("SET GLOBAL binlog_row_metadata = 'MINIMAL', binlog_row_image = 'MINIMAL'",))
            problems = src.cdc_prerequisite_problems("t")
        finally:
            _run(mysql_config, ("SET GLOBAL binlog_row_metadata = 'FULL', binlog_row_image = 'FULL'",))
    finally:
        src.close()
    assert len(problems) == 2 and "binlog_row_image is 'MINIMAL'" in problems[0]
    assert "binlog_row_metadata is 'MINIMAL'" in problems[1]

    src = _source({**mysql_config, "user": user, "password": "pw"})
    try:
        ungranted = src.cdc_prerequisite_problems("t")
    finally:
        src.close()
    assert len(ungranted) == 2
    assert "REPLICATION CLIENT" in ungranted[0] and "needs REPLICATION SLAVE" in ungranted[1]
    _run(mysql_config, (f"GRANT REPLICATION SLAVE, REPLICATION CLIENT ON *.* TO '{user}'@'%%'",))
    src = _source({**mysql_config, "user": user, "password": "pw"})
    try:
        assert src.cdc_prerequisite_problems("t") == []
        # And with only those grants the read itself works.
        assert list(src.extract("t", read_of({"slot": f"dr_slot_{uuid.uuid4().hex}", "checkpoint": None}))) == []
    finally:
        src.close()


def test_a_cancel_stops_a_read_of_the_log(mysql_config, mocker):
    _run(mysql_config, ("CREATE TABLE t (id int PRIMARY KEY)",))
    cdc = _Cdc(mysql_config, "t")
    cdc.run()
    _run(mysql_config, *[(f"INSERT INTO t VALUES ({i})",) for i in range(1, 6)])
    src = _source(mysql_config)
    try:
        read = src.extract("t", read_of(cdc.state))
        assert next(read).data == {"id": 1}
        src.cancel()
        with pytest.raises(RuntimeError, match="canceled"):
            list(read)
        assert src.checkpoint() is None
    finally:
        src.close()


# --- against MariaDB ---


def test_mariadb_is_read_by_query_and_by_its_log(mariadb_config):
    _run(
        mariadb_config,
        ("CREATE TABLE t (id int PRIMARY KEY, name varchar(20), doc json, at timestamp(6) NULL, ref uuid)",),
        ("INSERT INTO t VALUES (1, 'a', '{\"a\": 1}', '2026-01-02 03:04:05', 'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11')",),
    )
    src = _source(mariadb_config)
    try:
        schema = src.discover("t")
        assert src.cdc_prerequisite_problems("t") == []
    finally:
        src.close()
    # MariaDB's JSON is text with a check, and says so.
    assert schema.columns == {
        "id": "integer",
        "name": "character varying(20)",
        "doc": "text",
        "at": "timestamp with time zone",
        "ref": "uuid",
    }
    cdc = _Cdc(mariadb_config, "t")
    [snapshot] = cdc.run()
    assert cdc.full and snapshot.data["at"] == datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    _run(
        mariadb_config,
        ("UPDATE t SET name = 'b' WHERE id = 1",),
        ("UPDATE t SET id = 2 WHERE id = 1",),
        ("INSERT INTO t (id) VALUES (3)",),
        ("DELETE FROM t WHERE id = 3",),
        ("TRUNCATE TABLE t",),
    )
    changes = cdc.run()
    # From the place the snapshot took, never from the start of the log: the first insert isn't replayed.
    assert [(r.operation, r.data["id"] if r.data else None) for r in changes] == [
        (Operation.UPDATE, 1),
        (Operation.DELETE, 1),
        (Operation.UPDATE, 2),
        (Operation.INSERT, 3),
        (Operation.DELETE, 3),
        (Operation.TRUNCATE, None),
    ]
    assert not cdc.full
    assert {**changes[0].data, "name": "a"} == snapshot.data
    assert cdc.run() == []


def test_mariadbs_compressed_log_is_a_configuration_error(mariadb_config):
    _run(mariadb_config, ("CREATE TABLE t (id int PRIMARY KEY, body text)",))
    cdc = _Cdc(mariadb_config, "t")
    cdc.run()
    src = _source(mariadb_config)
    try:
        _run(mariadb_config, ("SET GLOBAL log_bin_compress = ON, log_bin_compress_min_len = 10",))
        try:
            [problem] = src.cdc_prerequisite_problems("t")
            _run(mariadb_config, ("INSERT INTO t VALUES (1, REPEAT('a', 5000))",))
        finally:
            _run(mariadb_config, ("SET GLOBAL log_bin_compress = OFF, log_bin_compress_min_len = 256",))
    finally:
        src.close()
    assert "log_bin_compress is on" in problem
    with pytest.raises(PipelineConfigError, match="compressed changes"):
        cdc.run()


@pytest.mark.parametrize(
    "statements, rows",
    [
        (["ALTER TABLE t DROP PARTITION p0"], [11]),
        (["ALTER TABLE t TRUNCATE PARTITION p0"], [11]),
        (["ALTER TABLE t EXCHANGE PARTITION p0 WITH TABLE other"], [5, 11]),
        (["DROP TABLE t", "CREATE TABLE t (id int PRIMARY KEY)", "INSERT INTO t VALUES (7)"], [7]),
        (["RENAME TABLE t TO old, other TO t"], [5]),
        (["ALTER TABLE t RENAME TO old", "ALTER TABLE other RENAME TO t"], [5]),
    ],
    ids=["drop partition", "truncate partition", "exchange partition", "drop", "rename", "alter rename"],
)
@pytest.mark.parametrize("server", ["mysql_config", "mariadb_config"])
def test_rows_a_statement_replaced_unlogged_are_read_again(request, server, statements, rows):
    config = request.getfixturevalue(server)
    _run(
        config,
        (
            "CREATE TABLE t (id int PRIMARY KEY) PARTITION BY RANGE (id) "
            "(PARTITION p0 VALUES LESS THAN (10), PARTITION p1 VALUES LESS THAN (20))",
        ),
        ("CREATE TABLE other (id int PRIMARY KEY)",),
        ("INSERT INTO t VALUES (1), (11)",),
        ("INSERT INTO other VALUES (5)",),
    )
    cdc = _Cdc(config, "t")
    cdc.run()
    _run(config, ("INSERT INTO t VALUES (2)",), *[(s,) for s in statements])
    first, emptied, *again = cdc.run()
    assert (first.operation, first.data) == (Operation.INSERT, {"id": 2})
    assert (emptied.operation, emptied.data) == (Operation.TRUNCATE, {})
    assert sorted(r.data["id"] for r in again) == rows
    # The next run goes on from there, and reads nothing twice.
    _run(config, ("INSERT INTO t VALUES (12)",))
    assert [r.data["id"] for r in cdc.run()] == [12]


def test_another_databases_table_of_the_same_name_is_not_ours(mysql_config):
    other = f"{mysql_config['database']}_b"
    _run(
        mysql_config,
        ("CREATE TABLE t (id int PRIMARY KEY)",),
        (f"CREATE DATABASE {other}",),
        (f"CREATE TABLE {other}.t (id int PRIMARY KEY)",),
        ("INSERT INTO t VALUES (1)",),
    )
    cdc = _Cdc(mysql_config, "t")
    cdc.run()
    _run(mysql_config, (f"DROP TABLE {other}.t",), (f"DROP DATABASE {other}",), ("INSERT INTO t VALUES (2)",))
    assert [(r.operation, r.data) for r in cdc.run()] == [(Operation.INSERT, {"id": 2})]


@pytest.mark.parametrize("action", ["ON DELETE CASCADE", "ON UPDATE CASCADE", "ON DELETE SET NULL"])
@pytest.mark.parametrize("server", ["mysql_config", "mariadb_config"])
def test_a_foreign_key_that_changes_rows_unlogged_is_a_missing_prerequisite(request, server, action):
    config = request.getfixturevalue(server)
    _run(
        config,
        ("CREATE TABLE parent (id int PRIMARY KEY)",),
        (
            f"CREATE TABLE child (id int PRIMARY KEY, p int, CONSTRAINT kin FOREIGN KEY (p) REFERENCES parent (id) {action})",
        ),
        ("CREATE TABLE safe (id int PRIMARY KEY, p int, FOREIGN KEY (p) REFERENCES parent (id))",),
    )
    src = _source(config)
    try:
        [problem] = src.cdc_prerequisite_problems("child")
        assert "foreign key kin" in problem and "FULL_LOAD" in problem
        assert src.cdc_prerequisite_problems("safe") == src.cdc_prerequisite_problems("parent") == []
    finally:
        src.close()


@pytest.mark.parametrize("setting, logged", [("OFF", True), ("ON", False), (None, False)])
def test_cascades_count_as_logged_only_where_mysql_does_them_itself(mocker, setting, logged):
    src = MySqlSource()
    mocker.patch.object(src, "_query", return_value=[("innodb_native_foreign_keys", setting)] if setting else [])
    assert src._logs_cascades() is logged


def test_changes_are_followed_whatever_the_case_of_the_name(mysql_folding_config):
    _run(mysql_folding_config, ("CREATE TABLE Orders (id int PRIMARY KEY)",), ("INSERT INTO Orders VALUES (1)",))
    cdc = _Cdc({**mysql_folding_config, "database": mysql_folding_config["database"].upper()}, "Orders")
    cdc.run()
    _run(
        mysql_folding_config,
        ("INSERT INTO ORDERS VALUES (2)",),
        ("TRUNCATE TABLE oRders",),
        ("INSERT INTO orders VALUES (3)",),
        ("RENAME TABLE Orders TO old, old TO orders",),
    )
    assert [(r.operation.value, r.data.get("id")) for r in cdc.run()] == [
        ("INSERT", 2),
        ("TRUNCATE", None),
        ("INSERT", 3),
        ("TRUNCATE", None),
        ("INSERT", 3),
    ]


@pytest.mark.parametrize("server", ["mysql_config", "mariadb_config"])
def test_a_float_is_read_with_every_digit_and_followed_as_a_cursor(request, server):
    config = request.getfixturevalue(server)
    _run(
        config,
        ("CREATE TABLE t (id int PRIMARY KEY, v float)",),
        ("INSERT INTO t VALUES (1, 0.7), (2, 16777216), (3, 0.7), (4, 0.5)",),
    )
    values = {r.data["id"]: r.data["v"] for r in _read(config, "t")}
    assert values[2] == 16777216 and values[1] == values[3] == 0.699999988079071
    cdc = _Cdc(config, "t")
    cdc.run()
    _run(config, ("INSERT INTO t VALUES (5, 0.7)",))
    assert [r.data["v"] for r in cdc.run()] == [values[1]]
    # A watermark saved as the six digits an earlier read had is the column's nearest value.
    for saved in (values[1], 0.7):
        state = {"cursor_column": "v", "cursor_value": saved, "inclusive": True}
        assert sorted(r.data["id"] for r in _read(config, "t", state)) == [1, 2, 3, 5]


def test_a_percent_sign_in_a_name_is_part_of_it(mysql_config):
    _run(
        mysql_config,
        ("CREATE TABLE `t%s` (id int PRIMARY KEY, `a%b` int)",),
        ("INSERT INTO `t%s` VALUES (1, 1), (2, 2)",),
    )
    assert [r.data for r in _read(mysql_config, "t%s")] == [{"id": 1, "a%b": 1}, {"id": 2, "a%b": 2}]
    state = {"cursor_column": "a%b", "cursor_value": 2, "inclusive": True}
    assert [r.data["id"] for r in _read(mysql_config, "t%s", state)] == [2]
    capped = {**state, "key_columns": ["id"], "row_limit": 1, "resume": {"cursor": 1, "key": [1]}}
    assert [r.data["id"] for r in _read(mysql_config, "t%s", capped)] == [2]


def test_a_read_stopped_early_leaves_the_rest_of_the_table_unread(mysql_config):
    _run(
        mysql_config,
        ("CREATE TABLE t (id int PRIMARY KEY AUTO_INCREMENT, v varchar(1000))",),
        ("INSERT INTO t (v) VALUES (REPEAT('x', 1000))",),
        *[("INSERT INTO t (v) SELECT v FROM t",)] * 15,
    )
    src = _source(mysql_config)
    try:
        for read in (lambda: src.extract("t", None), lambda: src.extract_batches("t", ["id", "v"])):
            rows = read()
            next(rows)
            conn = src._text_conn or src._conn
            wire = conn._rfile
            rows.close()
            assert wire.closed and conn._sock is None
            src.connect(mysql_config)
    finally:
        src.close()


def test_a_later_part_of_a_capped_read_starts_where_the_last_one_ended(mysql_config):
    _run(
        mysql_config,
        ("CREATE TABLE t (id int PRIMARY KEY AUTO_INCREMENT, k2 int, c int, KEY (c, id))",),
        ("INSERT INTO t (c) VALUES (1)",),
        *[("INSERT INTO t (c) SELECT id FROM t",)] * 13,
        ("ANALYZE TABLE t",),
    )
    src = _source(mysql_config)
    try:
        resume, read = None, []
        for _ in range(8):
            src._query("FLUSH STATUS")
            state = {"cursor_column": "c", "key_columns": ["id"], "row_limit": 1000, "resume": resume}
            read += [r.data["id"] for r in src.extract("t", read_of(state))]
            resume = src.resume_position()
            [(_, walked)] = src._query("SHOW STATUS LIKE 'Handler_read_next'")
            assert int(walked) < 1500
        assert len(set(read)) == len(read) == 8000
    finally:
        src.close()
