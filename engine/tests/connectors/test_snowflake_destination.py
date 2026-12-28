from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from ferryman.connectors.base import JsonText, SourceSchema
from ferryman.connectors.column_type import parse
from ferryman.connectors.destinations.snowflake import (
    SnowflakeDestination,
    _normalized,
    _pg_array,
    _private_key,
    _staged,
    _target_type,
    _text,
    _widening,
)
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
    made_with(monkeypatch, SnowflakeDestination, curated_columns=frozenset({"_deleted_at"}))


STAGING = "_dr_staging_snowflaketest"


def _rec(data, operation=None):
    return Record(stream="t", data=data, extracted_at=datetime.now(timezone.utc), operation=operation)


# The type mapping and its parts, with no account ----------------------------------------------


@pytest.mark.parametrize(
    ("canonical", "expected"),
    [
        ("integer", "NUMBER(38,0)"),
        ("bigint", "NUMBER(38,0)"),
        ("numeric(12,2)", "NUMBER(12,2)"),
        ("numeric", "NUMBER(38,18)"),
        ("numeric(50,40)", "NUMBER(38,37)"),
        ("numeric(38,38)", "NUMBER(38,37)"),
        ("numeric(5,-2)", "NUMBER(7,0)"),
        ("numeric(3,5)", "NUMBER(5,5)"),
        ("double precision", "FLOAT"),
        ("real", "FLOAT"),
        ("boolean", "BOOLEAN"),
        ("text", "VARCHAR"),
        ("character varying(20)", "VARCHAR"),
        ("character(3)", "VARCHAR"),
        ("date", "DATE"),
        ("timestamp with time zone", "TIMESTAMP_TZ(9)"),
        ("timestamp(7) with time zone", "TIMESTAMP_TZ(9)"),
        ("timestamp without time zone", "TIMESTAMP_NTZ(9)"),
        ("time without time zone", "TIME(9)"),
        ("time with time zone", "VARCHAR"),
        ("jsonb", "VARIANT"),
        ("integer[]", "VARIANT"),
        ("uuid", "VARCHAR(36)"),
        ("bytea", "BINARY"),
        ("interval", "VARCHAR"),
    ],
)
def test_a_canonical_type_maps_to_a_snowflake_type(canonical, expected):
    assert _target_type(canonical) == expected


def test_desc_tables_types_read_as_the_mapping_writes_them():
    assert _normalized("VARCHAR(16777216)") == "VARCHAR"
    assert _normalized("VARCHAR(134217728)") == "VARCHAR"
    assert _normalized("VARCHAR(36)") == "VARCHAR(36)"
    assert _normalized("BINARY(8388608)") == "BINARY"
    assert _normalized("NUMBER(38,0)") == "NUMBER(38,0)"


def test_only_a_wider_type_of_the_same_kind_is_a_widening():
    assert _widening("NUMBER(10,2)", "NUMBER(12,2)")
    assert not _widening("NUMBER(10,2)", "NUMBER(12,4)")  # Snowflake won't change a scale
    assert not _widening("NUMBER(12,2)", "NUMBER(10,2)")
    assert _widening("VARCHAR(36)", "VARCHAR")
    assert not _widening("VARCHAR", "VARCHAR(36)")
    assert not _widening("VARCHAR", "NUMBER(38,0)")


def test_values_are_staged_as_the_text_the_merge_reads():
    assert _text(True) == "true"
    assert _text(Decimal("1.50")) == "1.50"
    assert _text(float("nan")) == "nan"
    assert _text(b"\x00\xff") == "00ff"
    assert _text([1, None]) == "[1, null]"
    assert _text(datetime(2026, 1, 2, 3, 4, 5, 123456, tzinfo=timezone.utc)) == "2026-01-02T03:04:05.123456+00:00"
    assert _text(None) is None


def test_a_numeric_is_listed_as_cut_only_where_snowflakes_scale_is_less():
    lossy = {
        loss["column"]
        for loss in SnowflakeDestination.lossy_columns(
            {"a": "numeric", "b": "numeric(38,38)", "c": "numeric(5,-2)", "d": "numeric(12,2)"}, []
        )
    }
    assert lossy == {"a", "b"}


def test_an_array_keeps_its_elements_types():
    assert _staged("xs", [Decimal("1.50"), None, 2], "numeric[]") == "[1.50,null,2]"
    assert _staged("xs", [JsonText('{"a": 1.0}')], "jsonb[]") == '[{"a": 1.0}]'
    assert _staged("xs", [float("nan")], "double precision[]") == '["nan"]'
    assert _staged("xs", ['a"b'], "text[]") == '["a\\"b"]'
    # A bytea[] reaches it as memoryviews: their hex, as a bytea alone, never their addresses.
    assert _staged("xs", [memoryview(b"\x00\xff"), None, b""], "bytea[]") == '["00ff",null,""]'


def test_an_array_cdc_carries_as_postgres_text_is_read_as_a_snapshot_reads_it():
    assert _staged("xs", "{1,2}", "integer[]") == "[1,2]"
    assert _staged("xs", "{}", "integer[]") == "[]"
    assert _staged("xs", "{{1.50,NULL},{2,3}}", "numeric[]") == "[[1.50,null],[2,3]]"
    assert _staged("xs", '{"a b","c\\"d",NULL,"NULL"}', "text[]") == '["a b","c\\"d",null,"NULL"]'
    assert _staged("xs", "{t,f}", "boolean[]") == "[true,false]"
    assert _staged("xs", '{"{\\"a\\": 1}"}', "jsonb[]") == '[{"a": 1}]'
    assert _staged("xs", "[0:1]={1,2}", "integer[]") == "[1,2]"
    with pytest.raises(PipelineConfigError, match="A value of column xs isn't a integer\\[\\] array") as failed:
        _staged("xs", "{1,x}", "integer[]")
    assert "{1,x}" not in str(failed.value)
    with pytest.raises(ValueError):
        _pg_array("{1,2", parse("integer"))


def test_a_bytea_cdc_carries_as_hex_text_is_staged_as_hex():
    assert _staged("b", "\\x00ff", "bytea") == "00ff"
    assert _staged("b", b"\x00\xff", "bytea") == "00ff"


def test_a_value_larger_than_snowflake_holds_is_refused_naming_its_column():
    with pytest.raises(PipelineConfigError, match="A value of column b is larger than Snowflake's 8388608 bytes"):
        _staged("b", b"\x00" * (8_388_608 + 1), "bytea")
    _staged("b", b"\x00" * 8_388_608, "bytea")
    with pytest.raises(PipelineConfigError, match="A value of column t is larger than Snowflake's 16777216 bytes"):
        _staged("t", "é" * (16_777_216 // 2 + 1), "text")


def test_a_private_key_pasted_without_its_line_breaks_still_reads():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    expected = key.private_bytes(
        serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    assert _private_key(pem, None) == expected
    assert _private_key(pem.replace("\n", " "), None) == expected
    with pytest.raises(PipelineConfigError, match="isn't a readable PEM private key") as failed:
        _private_key("-----BEGIN PRIVATE KEY-----notakey-----END PRIVATE KEY-----", None)
    assert "notakey" not in str(failed.value)


def test_an_encrypted_private_key_reads_with_its_passphrase_and_never_without():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(b"s3cret"),
    ).decode()
    assert "ENCRYPTED PRIVATE KEY" in pem
    expected = key.private_bytes(
        serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    assert _private_key(pem.replace("\n", " "), "s3cret") == expected
    for wrong in (None, "nope"):
        with pytest.raises(PipelineConfigError, match="passphrase is wrong") as failed:
            _private_key(pem, wrong)
        assert "s3cret" not in str(failed.value)


@pytest.mark.parametrize(
    ("form", "encryption"),
    [("PKCS8", None), ("PKCS8", b"s3cret"), ("TraditionalOpenSSL", None)],
    ids=["pkcs8", "encrypted-pkcs8", "pkcs1"],
)
def test_a_key_is_read_with_or_without_its_markers_whatever_its_format(form, encryption):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        getattr(serialization.PrivateFormat, form),
        serialization.BestAvailableEncryption(encryption) if encryption else serialization.NoEncryption(),
    ).decode()
    expected = key.private_bytes(
        serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    passphrase = encryption.decode() if encryption else None
    body = "".join(line for line in pem.splitlines() if not line.startswith("-----"))
    assert _private_key(pem, passphrase) == expected
    assert _private_key(body, passphrase) == expected


def test_upper_snake_names_are_checked_for_clashes_and_names_without_a_form():
    dest = SnowflakeDestination()
    dest.target_options = {"names": "upper_snake"}
    assert dest.column_name("orderId") == "ORDER_ID"
    problems = dest.name_problems(["orderId", "order_id", "prénom"])
    assert any("orderId and order_id are both ORDER_ID" in p for p in problems)
    assert any("prénom has no upper snake case form" in p for p in problems)
    # Staged under its own name, which Snowflake limits, whatever its upper snake case form.
    long = "x" + "_" * 255 + "y"
    assert any("is 257 characters, more than Snowflake's 255" in p for p in dest.name_problems([long]))
    dest.target_options = {"names": "as_source"}
    assert dest.column_name("orderId") == "orderId"
    assert dest.name_problems(["orderId", "order_id", "prénom"]) == []


def test_the_default_table_follows_the_naming_choice():
    assert SnowflakeDestination.default_table("orderLines", {"names": "upper_snake"}) == "ORDER_LINES"
    assert SnowflakeDestination.default_table("orderLines", {}) == "ORDER_LINES"
    assert SnowflakeDestination.default_table("orderLines", {"names": "as_source"}) == "orderLines"
    assert SnowflakeDestination.default_table("prénom", {}) == "prénom"


def test_connect_checks_the_accounts_host_before_signing_in(mocker):
    from ferryman.connectors.destinations import snowflake

    check = mocker.patch.object(snowflake, "check_endpoint", side_effect=PipelineConfigError("not a server's address"))
    with pytest.raises(PipelineConfigError, match="not a server's address"):
        SnowflakeDestination().connect({"account": "MyOrg-MyAccount", "private_key": "x", "user": "u"})
    check.assert_called_once_with("myorg-myaccount.snowflakecomputing.com", 443, destination=True, https=True)


@pytest.mark.parametrize(("set_by_operator", "expected"), [(None, "true"), ("false", "false")])
def test_the_drivers_cloud_metadata_probing_is_off_unless_the_operator_wants_it(
    mocker, monkeypatch, set_by_operator, expected
):
    from ferryman.connectors.destinations import snowflake

    if set_by_operator is None:
        monkeypatch.delenv("SNOWFLAKE_DISABLE_PLATFORM_DETECTION", raising=False)
    else:
        monkeypatch.setenv("SNOWFLAKE_DISABLE_PLATFORM_DETECTION", set_by_operator)
    mocker.patch.object(snowflake, "check_endpoint", side_effect=PipelineConfigError("stop here"))
    with pytest.raises(PipelineConfigError):
        SnowflakeDestination().connect({"account": "myorg-myaccount", "private_key": "x", "user": "u"})
    import os

    assert os.environ["SNOWFLAKE_DISABLE_PLATFORM_DETECTION"] == expected


def test_an_account_that_isnt_an_identifier_is_refused_before_any_connection():
    with pytest.raises(PipelineConfigError, match="isn't a Snowflake account identifier"):
        SnowflakeDestination().connect({"account": "evil.com/x", "private_key": "x", "user": "u"})


# Against the account ------------------------------------------------------------------------


def _connect(config, names="upper_snake"):
    dest = SnowflakeDestination()
    dest.target_options = {"names": names}
    dest.connect(config)
    return dest


def _load(config, records, schema, names="upper_snake", table="ORDERS", write_mode=WriteMode.MERGE):
    dest = _connect(config, names)
    try:
        changes = dest.prepare_staging_table(STAGING, table, schema, ["orderId"])
        dest.write_staging(STAGING, iter(records))
        result = dest.merge_to_final(
            STAGING, table, ["orderId"], write_mode, DeleteStrategy.IGNORE, refill=changes.refill
        )
        dest.drop_staging_table(STAGING)
    finally:
        dest.close()
    return result, changes


def _query(config, sql):
    dest = _connect(config)
    try:
        return dest._rows(sql)
    finally:
        dest.close()


def test_upper_snake_writes_snowflakes_own_names(snowflake_config):
    schema = SourceSchema(stream="orders", columns={"orderId": "integer", "unitPrice": "numeric(12,2)"})
    result, _ = _load(snowflake_config, [_rec({"orderId": 1, "unitPrice": Decimal("9.50")})], schema)
    assert result.records_inserted == 1
    # Unquoted, as Snowflake's convention reads them.
    rows = _query(
        snowflake_config,
        f"SELECT ORDER_ID, UNIT_PRICE, _EXTRACTED_AT IS NOT NULL FROM {snowflake_config['schema']}.ORDERS",
    )
    assert rows == [(1, Decimal("9.50"), True)]


def test_upper_snake_names_the_lineage_columns_with_their_underscore(snowflake_config, monkeypatch):
    # #451: upper snake case would make _run_id RUN_ID, a name a source column can have.
    made_with(
        monkeypatch,
        SnowflakeDestination,
        curated_columns=frozenset({"_deleted_at", "_run_id", "_first_seen_at"}),
        run_id="6f1c2b4e-0d6a-4a52-9a3e-2f0c7f3d1b11",
    )
    schema = SourceSchema(stream="orders", columns={"orderId": "integer", "runId": "text"})
    _load(snowflake_config, [_rec({"orderId": 1, "runId": "theirs"})], schema)
    rows = _query(
        snowflake_config,
        f"SELECT RUN_ID, _RUN_ID, _FIRST_SEEN_AT = _EXTRACTED_AT FROM {snowflake_config['schema']}.ORDERS",
    )
    assert rows == [("theirs", "6f1c2b4e-0d6a-4a52-9a3e-2f0c7f3d1b11", True)]


def test_as_in_the_source_keeps_every_name(snowflake_config):
    schema = SourceSchema(stream="orders", columns={"orderId": "integer", "unitPrice": "numeric(12,2)"})
    _load(
        snowflake_config,
        [_rec({"orderId": 1, "unitPrice": Decimal("9.50")})],
        schema,
        names="as_source",
        table="orders",
    )
    rows = _query(
        snowflake_config,
        f'SELECT "orderId", "unitPrice", "_extracted_at" IS NOT NULL FROM "{snowflake_config["schema"]}"."orders"',
    )
    assert rows == [(1, Decimal("9.50"), True)]


def test_a_sign_in_snowflake_refuses_is_a_configuration_error(snowflake_config):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = other.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    with pytest.raises(PipelineConfigError, match="Snowflake refused the sign-in"):
        SnowflakeDestination().connect({**snowflake_config, "private_key": pem.decode()})


def test_a_warehouse_the_role_cant_use_is_named(snowflake_config):
    with pytest.raises(PipelineConfigError, match="warehouse NO_SUCH_WH doesn't exist, or the role can't use it"):
        SnowflakeDestination().connect({**snowflake_config, "warehouse": "NO_SUCH_WH"})


# Change batches (CDC), ported from the SQL Server destination's cases ---------------------------

USERS = SourceSchema(stream="users", columns={"id": "integer", "name": "text"})


def _apply(config, records, delete=DeleteStrategy.HARD_DELETE, full_snapshot=False, schema=USERS):
    dest = _connect(config, "as_source")
    try:
        changes = dest.prepare_staging_table(STAGING, "users", schema, ["id"])
        dest.write_staging(STAGING, iter(records))
        return dest.apply_changes(STAGING, "users", ["id"], delete, full_snapshot=full_snapshot, refill=changes.refill)
    finally:
        dest.close()


def _users(config, columns='"id", "name"', where="TRUE"):
    return sorted(_query(config, f'SELECT {columns} FROM "{config["schema"]}"."users" WHERE {where}'))


def _marked(config):
    return _users(config, '"id", IFF("_deleted_at" IS NULL, 0, 1)')


def test_changes_upsert_and_delete(snowflake_config):
    cfg = snowflake_config
    _apply(cfg, [_rec({"id": 1, "name": "Ada"}, Operation.INSERT), _rec({"id": 2, "name": "Bo"}, Operation.INSERT)])
    result = _apply(
        cfg,
        [
            _rec({"id": 1, "name": "Ada2"}, Operation.UPDATE),
            _rec({"id": 2}, Operation.DELETE),
            _rec({"id": 3, "name": "Cy"}, Operation.INSERT),
        ],
    )
    assert _users(cfg) == [(1, "Ada2"), (3, "Cy")]
    assert (result.records_inserted, result.records_updated, result.records_deleted) == (1, 1, 1)


def test_a_change_batch_writes_nothing_for_a_change_the_table_already_has(snowflake_config):
    cfg = snowflake_config
    for delete in (DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE, DeleteStrategy.IGNORE):
        _apply(cfg, [_rec({"id": 1, "name": "Ada"}, Operation.INSERT)], delete=delete)
        first = _users(cfg, '"_extracted_at"')
        result = _apply(cfg, [_rec({"id": 1, "name": "Ada"}, Operation.UPDATE)], delete=delete)
        assert (result.records_inserted, result.records_updated, result.records_deleted) == (0, 0, 0), delete
        assert _users(cfg, '"_extracted_at"') == first


def test_ignore_skips_deletes_and_a_truncate_clears_only_what_came_before_it(snowflake_config):
    cfg = snowflake_config
    _apply(
        cfg,
        [_rec({"id": 1, "name": "Ada"}, Operation.INSERT), _rec({"id": 1}, Operation.DELETE)],
        delete=DeleteStrategy.IGNORE,
    )
    assert _users(cfg) == [(1, "Ada")]
    _apply(
        cfg,
        [
            _rec({"id": 2, "name": "Bo"}, Operation.INSERT),
            _rec({}, Operation.TRUNCATE),
            _rec({"id": 3, "name": "Cy"}, Operation.INSERT),
        ],
    )
    assert _users(cfg) == [(3, "Cy")]


def test_a_column_an_event_left_out_keeps_the_newest_value_sent(snowflake_config):
    cfg = snowflake_config
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": "text", "bio": "text"})
    _apply(cfg, [_rec({"id": 1, "name": "Ada", "bio": "long"}, Operation.INSERT)], schema=schema)
    _apply(
        cfg,
        [
            _rec({"id": 1, "name": "Ada2"}, Operation.UPDATE),
            _rec({"id": 2, "name": "Bo", "bio": "b1"}, Operation.INSERT),
            _rec({"id": 2, "name": "Bo2"}, Operation.UPDATE),
        ],
        schema=schema,
    )
    assert _users(cfg, '"id", "name", "bio"') == [(1, "Ada2", "long"), (2, "Bo2", "b1")]


def test_a_full_snapshot_deletes_keys_it_no_longer_has_and_never_empties_the_table(snowflake_config):
    cfg = snowflake_config
    _apply(cfg, [_rec({"id": 1, "name": "Ada"}, Operation.INSERT), _rec({"id": 2, "name": "Bo"}, Operation.INSERT)])
    with pytest.raises(RuntimeError, match="refusing to remove the 2 rows"):
        _apply(cfg, [_rec({"id": 1}, Operation.DELETE)], full_snapshot=True)
    assert _users(cfg) == [(1, "Ada"), (2, "Bo")]
    _apply(cfg, [_rec({"id": 2, "name": "Bo"}, Operation.INSERT)], full_snapshot=True)
    assert _users(cfg) == [(2, "Bo")]


def test_soft_delete_marks_a_deleted_key_and_clears_a_returning_one(snowflake_config):
    cfg = snowflake_config
    soft = DeleteStrategy.SOFT_DELETE
    _apply(
        cfg,
        [_rec({"id": 1, "name": "Ada"}, Operation.INSERT), _rec({"id": 2, "name": "Bo"}, Operation.INSERT)],
        delete=soft,
    )
    result = _apply(
        cfg,
        [
            _rec({"id": 1, "name": "Ada2"}, Operation.UPDATE),
            _rec({"id": 2}, Operation.DELETE),
            _rec({"id": 9}, Operation.DELETE),  # never in the table: left alone
        ],
        delete=soft,
    )
    assert _users(cfg) == [(1, "Ada2"), (2, "Bo")]
    assert _marked(cfg) == [(1, 0), (2, 1)]
    assert (result.records_updated, result.records_deleted) == (1, 1)
    marked = _users(cfg, '"_deleted_at"', '"id" = 2')
    assert _apply(cfg, [_rec({"id": 2}, Operation.DELETE)], delete=soft).records_deleted == 0
    assert _users(cfg, '"_deleted_at"', '"id" = 2') == marked
    _apply(cfg, [_rec({"id": 2}, Operation.DELETE), _rec({"id": 2, "name": "Bo2"}, Operation.INSERT)], delete=soft)
    assert _users(cfg) == [(1, "Ada2"), (2, "Bo2")]
    assert _marked(cfg) == [(1, 0), (2, 0)]


def test_soft_delete_marks_what_a_truncate_or_a_full_snapshot_lacks(snowflake_config):
    cfg = snowflake_config
    soft = DeleteStrategy.SOFT_DELETE
    _apply(
        cfg, [_rec({"id": i, "name": n}, Operation.INSERT) for i, n in [(1, "Ada"), (2, "Bo"), (3, "Cy")]], delete=soft
    )
    result = _apply(cfg, [_rec({}, Operation.TRUNCATE), _rec({"id": 2, "name": "Bo2"}, Operation.INSERT)], delete=soft)
    assert _marked(cfg) == [(1, 1), (2, 0), (3, 1)]
    assert (result.records_updated, result.records_deleted) == (1, 2)
    result = _apply(cfg, [_rec({"id": 1, "name": "Ada"}, Operation.INSERT)], delete=soft, full_snapshot=True)
    assert _marked(cfg) == [(1, 0), (2, 1), (3, 1)]
    assert result.records_deleted == 1


# A type change and the catalog ------------------------------------------------------------------


def test_a_narrowed_type_stops_or_keeps_the_old_column_and_refills(snowflake_config):
    cfg = snowflake_config
    wide = SourceSchema(stream="orders", columns={"orderId": "integer", "note": "text"})
    _load(cfg, [_rec({"orderId": 1, "note": "12"})], wide)
    narrow = SourceSchema(stream="orders", columns={"orderId": "integer", "note": "integer"})
    dest = _connect(cfg)
    try:
        with pytest.raises(PipelineConfigError, match="Incompatible type change for .*NOTE: VARCHAR -> NUMBER"):
            dest.prepare_staging_table(STAGING, "ORDERS", narrow, ["orderId"])
        changes = dest.prepare_staging_table(
            STAGING, "ORDERS", narrow, ["orderId"], type_change=TypeChangePolicy.REBUILD
        )
        [change] = changes.changes
        assert change["change"] == "kept_as" and change["kept_as"].startswith("NOTE_BEFORE_")
        assert changes.refill == ["NOTE"]
        dest.write_staging(STAGING, iter([_rec({"orderId": 1, "note": 12})]))
        dest.merge_to_final(STAGING, "ORDERS", ["orderId"], WriteMode.MERGE, DeleteStrategy.IGNORE, refill=["NOTE"])
        # Refilled, then no longer owed.
        assert dest.prepare_staging_table(STAGING, "ORDERS", narrow, ["orderId"]).refill == []
    finally:
        dest.close()
    kept = change["kept_as"]
    assert _query(cfg, f"SELECT ORDER_ID, NOTE, {kept} FROM {cfg['schema']}.ORDERS") == [(1, 12, "12")]


def test_the_catalog_describes_what_ferryman_wrote(snowflake_config):
    cfg = snowflake_config
    schema = SourceSchema(stream="orders", columns={"orderId": "integer", "unitPrice": "numeric(12,2)"})
    _load(cfg, [_rec({"orderId": 1, "unitPrice": Decimal("9.50")})], schema)
    dest = _connect(cfg)
    try:
        assert cfg["schema"] in dest.list_namespaces()
        described = dest.describe_table(cfg["schema"], "ORDERS")
        assert described is not None
        assert [(c.name, c.type) for c in described.columns][:2] == [
            ("ORDER_ID", "NUMBER(38,0)"),
            ("UNIT_PRICE", "NUMBER(12,2)"),
        ]
        assert described.key == ["ORDER_ID"]
        assert dest.describe_table(cfg["schema"], "NOPE") is None
    finally:
        dest.close()


# Review of #446 ----------------------------------------------------------------------------------


def test_a_source_column_named_like_a_staging_column_in_any_case_is_refused():
    schema = SourceSchema(stream="orders", columns={"orderId": "integer", "_DR_SEQ": "text"})
    with pytest.raises(PipelineConfigError, match="_DR_SEQ; the _dr_ prefix is reserved"):
        SnowflakeDestination().prepare_staging_table(STAGING, "ORDERS", schema, ["orderId"])


def test_a_rebuild_stopped_after_renaming_the_old_column_is_finished_by_the_next_run(snowflake_config):
    cfg = snowflake_config
    _load(
        cfg,
        [_rec({"orderId": 1, "note": "12"})],
        SourceSchema(stream="o", columns={"orderId": "integer", "note": "text"}),
    )
    # What _rebuild had done when it stopped: the old column marked and renamed, the new not added.
    t = f"{cfg['schema']}.ORDERS"
    mark = "DataRoute: kept: the values of NOTE before its type changed from VARCHAR to NUMBER(38,0)."
    _query(cfg, f"ALTER TABLE {t} ALTER COLUMN NOTE COMMENT '{mark}'")
    _query(cfg, f"ALTER TABLE {t} RENAME COLUMN NOTE TO NOTE_BEFORE_20260101")
    narrow = SourceSchema(stream="o", columns={"orderId": "integer", "note": "integer"})
    dest = _connect(cfg)
    try:
        changes = dest.prepare_staging_table(
            STAGING, "ORDERS", narrow, ["orderId"], type_change=TypeChangePolicy.REBUILD
        )
    finally:
        dest.close()
    assert [(c["change"], c["kept_as"]) for c in changes.changes] == [("kept_as", "NOTE_BEFORE_20260101")]
    assert changes.refill == ["NOTE"] and changes.not_in_source == []


def test_a_new_key_is_declared_and_the_old_keys_not_null_dropped(snowflake_config):
    cfg = snowflake_config
    schema = SourceSchema(stream="t", columns={"id": "integer", "region": "text"})
    dest = _connect(cfg, "as_source")
    try:
        dest.prepare_staging_table(STAGING, "t", schema, ["id"])
        dest.write_staging(STAGING, iter([_rec({"id": 1, "region": "a"})]))
        dest.merge_to_final(STAGING, "t", ["id"], WriteMode.MERGE, DeleteStrategy.IGNORE)
        changes = dest.prepare_staging_table(STAGING, "t", schema, ["region"])
        assert [c for c in changes.changes if c["change"] == "key_replaced"] == [
            {"column": "region", "change": "key_replaced", "from": "id", "to": "region"}
        ]
        # A row with no id, which the old key's NOT NULL refused.
        dest.write_staging(STAGING, iter([_rec({"id": None, "region": "b"})]))
        dest.merge_to_final(STAGING, "t", ["region"], WriteMode.MERGE, DeleteStrategy.IGNORE)
        described = dest.describe_table(cfg["schema"], "t")
    finally:
        dest.close()
    assert described is not None and described.key == ["region"]
    assert _users_of(cfg, "t", '"id", "region"') == [(1, "a"), (None, "b")]


def test_a_table_holding_one_key_value_twice_is_refused_before_anything_is_written(snowflake_config):
    cfg = snowflake_config
    _query(cfg, f'CREATE TABLE "{cfg["schema"]}"."t" ("id" NUMBER, "name" VARCHAR)')
    _query(cfg, f"""INSERT INTO "{cfg["schema"]}"."t" VALUES (1, 'a'), (1, 'b'), (NULL, 'c'), (NULL, 'd')""")
    dest = _connect(cfg, "as_source")
    try:
        with pytest.raises(PipelineConfigError, match=r"has 1 values of the key \(id\) held by more than one row") as e:
            dest.prepare_staging_table(
                STAGING, "t", SourceSchema(stream="t", columns={"id": "integer", "name": "text"}), ["id"]
            )
        assert "'a'" not in str(e.value)
    finally:
        dest.close()


def _users_of(config, table, columns):
    return sorted(
        _query(config, f'SELECT {columns} FROM "{config["schema"]}"."{table}"'),
        key=lambda row: tuple((v is None, v) for v in row),
    )


def test_dropping_staging_a_session_never_made_leaves_a_table_of_that_name(snowflake_config):
    cfg = snowflake_config
    _query(cfg, f'CREATE TABLE "{cfg["schema"]}"."{STAGING}" (X NUMBER)')
    dest = _connect(cfg)
    try:
        dest.drop_staging_table(STAGING)
    finally:
        dest.close()
    assert _query(cfg, f'SELECT COUNT(*) FROM "{cfg["schema"]}"."{STAGING}"') == [(0,)]


def test_rows_staged_over_many_batches_and_uploads_are_all_merged(snowflake_config, monkeypatch):
    from ferryman.connectors.destinations import snowflake

    monkeypatch.setattr(snowflake, "_SPOOL_BYTES", 2_000)  # a few uploads, then one COPY
    cfg = snowflake_config
    schema = SourceSchema(stream="t", columns={"id": "integer", "name": "text"})
    dest = _connect(cfg, "as_source")
    try:
        dest.prepare_staging_table(STAGING, "t", schema, ["id"])
        for start in range(0, 300, 100):
            dest.write_staging(STAGING, iter(_rec({"id": i, "name": f"n{i}"}) for i in range(start, start + 100)))
        result = dest.merge_to_final(STAGING, "t", ["id"], WriteMode.APPEND, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert result.records_inserted == 300
    assert _query(cfg, f'SELECT COUNT(*), COUNT(DISTINCT "id") FROM "{cfg["schema"]}"."t"') == [(300, 300)]


def test_arrays_from_a_snapshot_and_from_cdc_land_as_the_same_variant(snowflake_config):
    import json

    cfg = snowflake_config
    schema = SourceSchema(stream="t", columns={"id": "integer", "xs": "numeric[]"})
    dest = _connect(cfg, "as_source")
    try:
        dest.prepare_staging_table(STAGING, "t", schema, ["id"])
        dest.write_staging(STAGING, iter([_rec({"id": 1, "xs": [Decimal("1.50"), None]}, Operation.INSERT)]))
        dest.write_staging(
            STAGING,
            iter(
                [_rec({"id": 2, "xs": "{1.50,NULL}"}, Operation.INSERT), _rec({"id": 3, "xs": "{}"}, Operation.INSERT)]
            ),
        )
        dest.apply_changes(STAGING, "t", ["id"], DeleteStrategy.HARD_DELETE)
    finally:
        dest.close()
    rows = _query(cfg, f'SELECT "id", TO_JSON("xs") FROM "{cfg["schema"]}"."t" ORDER BY "id"')
    assert [(i, json.loads(x)) for i, x in rows] == [(1, [1.5, None]), (2, [1.5, None]), (3, [])]


def test_a_pipeline_may_write_a_table_named_like_the_merges_own(snowflake_config):
    cfg = snowflake_config
    schema = SourceSchema(stream="t", columns={"id": "integer"})
    dest = _connect(cfg, "as_source")
    try:
        dest.prepare_staging_table(STAGING, "_dr_latest", schema, ["id"])
        dest.write_staging(STAGING, iter([_rec({"id": 1})]))
        assert (
            dest.merge_to_final(STAGING, "_dr_latest", ["id"], WriteMode.MERGE, DeleteStrategy.IGNORE).records_inserted
            == 1
        )
    finally:
        dest.close()
    assert _query(cfg, f'SELECT "id" FROM "{cfg["schema"]}"."_dr_latest"') == [(1,)]


# Second review of #446 ---------------------------------------------------------------------------


def test_a_json_number_with_an_exponent_is_written_without_one():
    # PARSE_JSON makes 1.234567890123456789e0 a DOUBLE and drops digits (measured); plain, it is exact.
    assert _staged("doc", JsonText('{"a": 1.234567890123456789e0, "b": "1e5"}'), "jsonb") == (
        '{"a":1.234567890123456789,"b":"1e5"}'
    )
    assert _staged("doc", JsonText('{"a": 1.5}'), "json") == '{"a": 1.5}'  # nothing to rewrite: as it was
    assert _staged("xs", [JsonText("[2.5E2]")], "jsonb[]") == "[[250]]"


def test_cdc_array_elements_are_written_as_a_snapshots_are():
    from datetime import timedelta

    assert _staged("b", '{"\\\\x00ff"}', "bytea[]") == _staged("b", [b"\x00\xff"], "bytea[]") == '["00ff"]'
    snapshot = [datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=5)))]
    assert _staged("t", '{"2024-01-01 22:04:05+00"}', "timestamp with time zone[]") == _staged(
        "t", snapshot, "timestamp with time zone[]"
    )
    assert _staged("t", '{"2024-01-02 03:04:05"}', "timestamp without time zone[]") == '["2024-01-02T03:04:05"]'
    assert _staged("t", "{infinity}", "timestamp without time zone[]") == '["infinity"]'


def test_a_cdc_time_with_a_zone_is_written_as_a_snapshots_is():
    from datetime import time, timedelta

    snapshot = time(9, 30, tzinfo=timezone(timedelta(hours=2)))
    assert _staged("t", "09:30:00+02", "time with time zone") == _staged("t", snapshot, "time with time zone")


def test_reserved_names_are_checked_by_the_names_the_table_has_in_either_mode():
    dest = SnowflakeDestination()
    for names in ("upper_snake", "as_source"):
        dest.target_options = {"names": names}
        assert any("_dr_ prefix is reserved" in p for p in dest.name_problems(["_DR_SEQ"])), names
    dest.target_options = {"names": "as_source"}
    assert any("collides with a curated column" in p for p in dest.name_problems(["_extracted_at"]))
    # In upper snake case it is EXTRACTED_AT, which collides with nothing.
    dest.target_options = {"names": "upper_snake"}
    assert dest.name_problems(["_extracted_at"]) == []


def test_files_a_dead_run_left_on_the_worker_are_removed_and_a_live_runs_kept(tmp_path, monkeypatch):
    import tempfile

    from ferryman.connectors import local_staging
    from ferryman.connectors.destinations.snowflake import _SPOOL_ROOT

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    live_dir, live_lock = local_staging.take(_SPOOL_ROOT, "_dr_staging_live")
    crashed = tmp_path / _SPOOL_ROOT / "_dr_staging_dead-x"
    crashed.mkdir()
    (crashed / "rows.jsonl").write_text("{}")
    try:
        assert SnowflakeDestination().cleanup_stale_staging_tables([]) == 1
        assert live_dir.exists() and not crashed.exists()
    finally:
        local_staging.release(live_dir, live_lock)


def test_a_run_canceled_between_its_statements_commits_nothing(snowflake_config):
    cfg = snowflake_config
    _load(
        cfg,
        [_rec({"orderId": 1, "unitPrice": Decimal("1.00")})],
        SourceSchema(stream="o", columns={"orderId": "integer", "unitPrice": "numeric(12,2)"}),
    )
    dest = _connect(cfg)
    try:
        dest.prepare_staging_table(
            STAGING,
            "ORDERS",
            SourceSchema(stream="o", columns={"orderId": "integer", "unitPrice": "numeric(12,2)"}),
            ["orderId"],
        )
        dest.write_staging(STAGING, iter([_rec({"orderId": 1, "unitPrice": Decimal("2.00")})]))
        latest = dest._latest

        def then_cancel(*args, **kwargs):
            latest(*args, **kwargs)
            dest.cancel()  # the claim lost while no statement ran

        dest._latest = then_cancel
        with pytest.raises(RuntimeError, match="canceled"):
            dest.merge_to_final(STAGING, "ORDERS", ["orderId"], WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert _query(cfg, f"SELECT UNIT_PRICE FROM {cfg['schema']}.ORDERS") == [(Decimal("1.00"),)]


# Third review of #446 ----------------------------------------------------------------------------


def test_a_json_number_too_long_for_a_decimal_is_written_as_it_is_never_expanded():
    assert _staged("doc", JsonText('{"n": 1e1000000000}'), "jsonb") == '{"n":1E+1000000000}'
    assert _staged("doc", JsonText('{"n": 1.5e3}'), "jsonb") == '{"n":1500}'


def test_a_json_object_with_a_key_twice_is_left_for_snowflake_to_refuse():
    doc = '{"a": 1, "a": 2, "n": 1e0}'
    assert _staged("doc", JsonText(doc), "json") == doc


def test_a_box_array_is_split_at_its_own_delimiter():
    assert _pg_array("{(1,1),(0,0);(2,2),(1,1)}", parse("box")) == ["(1,1),(0,0)", "(2,2),(1,1)"]


def test_a_staging_directory_is_never_in_place_without_its_lock(tmp_path, monkeypatch):
    import fcntl
    import os
    import tempfile

    from ferryman.connectors import local_staging

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    path, lock = local_staging.take("root", "_dr_staging_x")
    try:
        assert path.name.startswith("_dr_staging_x~") and (path / local_staging.LOCK_FILE).exists()
        other = os.open(path / local_staging.LOCK_FILE, os.O_RDWR)
        with pytest.raises(BlockingIOError):
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.close(other)
        # An unlocked directory of the same pipeline (an earlier attempt) is removed; this one kept.
        earlier = path.parent / "_dr_staging_x~earlier"
        earlier.mkdir()
        # An earlier version's directory ("-") may be in place before its lock: kept while active.
        legacy = path.parent / "_dr_staging_x-legacy"
        legacy.mkdir()
        assert local_staging.remove_stale("root", ["x"], set()) == 1
        assert path.exists() and not earlier.exists() and legacy.exists()
    finally:
        local_staging.release(path, lock)


def test_sql_canceled_between_two_statements_sends_no_more_and_rolls_back():
    dest = SnowflakeDestination()
    dest._conn = MagicMock()
    dest._conn.session_id = None
    dest._database = "DB"
    sent = []

    def statements(_stream):
        for statement in ("INSERT", "CREATE"):
            sent.append(statement)
            dest.cancel()
            yield MagicMock(rowcount=1)

    dest._conn.execute_stream.side_effect = statements

    with pytest.raises(RuntimeError, match="canceled"):
        dest.run_sql("INSERT INTO t VALUES (1); CREATE TABLE u (id NUMBER)")

    assert sent == ["INSERT"]
    ran = [call.args[0] for call in dest._conn.cursor.return_value.execute.call_args_list]
    assert ran == ['USE SCHEMA "DB"."PUBLIC"', "BEGIN", "ROLLBACK"]


def test_sql_runs_without_a_schema_when_the_connection_s_is_not_there_yet():
    import snowflake.connector

    dest = SnowflakeDestination()
    dest._conn = MagicMock()
    dest._conn.session_id = None
    dest._database = "DB"
    dest._schema = "NEW"
    ran = []

    def execute(sql, params=None):
        ran.append(sql)
        if sql.startswith("USE SCHEMA"):
            raise snowflake.connector.errors.ProgrammingError("Object does not exist")
        return MagicMock()

    dest._conn.cursor.return_value.execute.side_effect = execute
    dest._conn.execute_stream.return_value = iter([MagicMock(rowcount=0)])

    dest.run_sql('CREATE SCHEMA "NEW"')

    assert ran[:2] == ['USE SCHEMA "DB"."NEW"', "BEGIN"]


def test_sql_sets_each_parameter_on_the_session_and_sends_only_what_reads_it():
    dest = SnowflakeDestination()
    dest._conn = MagicMock()
    dest._conn.session_id = None
    dest._database = "DB"
    dest._conn.execute_stream.return_value = iter([MagicMock(rowcount=2)])
    values = {
        "params.day": Value(ParameterType.DATE, "2026-11-30"),
        "params.note": Value(ParameterType.TEXT, "'; DROP TABLE t; --"),
        "params.none": Value(ParameterType.INTEGER, None),
    }

    rows = dest.run_sql(
        "DELETE FROM t WHERE day = {{ params.day }} AND note = {{ params.note }} AND n = {{ params.none }}", values
    )

    assert rows == 2
    # A value goes only as a bound value of a SET of Ferryman's own.
    ran = [call.args for call in dest._conn.cursor.return_value.execute.call_args_list]
    assert ran[1:] == [
        ("BEGIN", None),
        ("SET FERRYMAN_P0 = %s", ("2026-11-30",)),
        ("SET FERRYMAN_P1 = %s", ("'; DROP TABLE t; --",)),
        ("COMMIT", None),
    ]
    sent = dest._conn.execute_stream.call_args.args[0].read()
    assert sent == (
        "DELETE FROM t WHERE day = ($FERRYMAN_P0::DATE) AND note = ($FERRYMAN_P1::VARCHAR) AND n = (NULL::BIGINT)"
    )


def test_a_canceled_run_makes_no_schema_change():
    dest = SnowflakeDestination()
    dest.cancel()
    with pytest.raises(RuntimeError, match="canceled"):
        dest._ddl("ALTER TABLE t ADD COLUMN c NUMBER")


def test_run_sql_runs_each_statement_and_commits(snowflake_config):
    dest = _connect(snowflake_config)
    try:
        # A name without a schema is the connection's schema's.
        dest.create_namespace(snowflake_config["schema"])
        dest.run_sql('CREATE TABLE "sql_step" ("id" NUMBER, "note" VARCHAR)')
        rows = dest.run_sql(
            'INSERT INTO "sql_step" VALUES (1, \'a;b\'), (2, \'c\'); UPDATE "sql_step" SET "note" = \'x\' WHERE "id" = 2'
        )
        assert rows == 1
        with pytest.raises(PipelineConfigError, match="does not exist"):
            dest.run_sql('INSERT INTO "sql_step" VALUES (3, \'d\'); SELECT * FROM "nowhere"')
    finally:
        dest.close()
    # The refused text's first statement was rolled back with it.
    assert sorted(_query(snowflake_config, f'SELECT "id", "note" FROM {snowflake_config["schema"]}."sql_step"')) == [
        (1, "a;b"),
        (2, "x"),
    ]


def test_run_sql_reads_each_parameter_as_a_value_of_its_type(snowflake_config):
    values = {
        "params.n": Value(ParameterType.INTEGER, "42"),
        "params.amount": Value(ParameterType.NUMBER, "12.5000000001"),
        "params.day": Value(ParameterType.DATE, "2026-11-30"),
        "run.started_at": Value(ParameterType.TIMESTAMP, "2026-12-02T21:33:57.123456+00:00"),
        "params.ok": Value(ParameterType.BOOLEAN, "true"),
        "params.note": Value(ParameterType.TEXT, "it's 100% text; DROP TABLE seen; -- \\ \u00e9"),
        "params.nothing": Value(ParameterType.INTEGER, None),
    }
    dest = _connect(snowflake_config)
    try:
        dest.create_namespace(snowflake_config["schema"])
        dest.run_sql(
            'CREATE TABLE "seen" ("n" NUMBER, "amount" NUMBER(38, 10), "day" DATE, "at" TIMESTAMP_TZ, "ok" BOOLEAN, '
            '"note" VARCHAR, "nothing" NUMBER)'
        )
        rows = dest.run_sql(
            'INSERT INTO "seen" SELECT {{ params.n }}, {{ params.amount }}, {{ params.day }}, {{ run.started_at }}, '
            "{{ params.ok }}, {{ params.note }}, {{ params.nothing }}",
            values,
        )
    finally:
        dest.close()
    assert rows == 1
    assert _query(
        snowflake_config,
        'SELECT "n", "amount", "day"::VARCHAR, "at" = \'2026-12-02T21:33:57.123456Z\'::TIMESTAMP_TZ, "ok", "note", '
        f'"nothing" FROM {snowflake_config["schema"]}."seen"',
    ) == [
        (42, Decimal("12.5000000001"), "2026-11-30", True, True, "it's 100% text; DROP TABLE seen; -- \\ \u00e9", None)
    ]
