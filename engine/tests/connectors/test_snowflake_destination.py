from datetime import datetime, timezone
from decimal import Decimal

import pytest

from ferryman.connectors.base import SourceSchema
from ferryman.connectors.destinations.snowflake import (
    SnowflakeDestination,
    _normalized,
    _private_key,
    _target_type,
    _text,
    _widening,
)
from ferryman.enums import DeleteStrategy, Operation, TypeChangePolicy, WriteMode
from ferryman.errors import PipelineConfigError
from ferryman.records import Record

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
        ("numeric(50,40)", "NUMBER(38,38)"),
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
    check.assert_called_once_with("myorg-myaccount.snowflakecomputing.com", 443, destination=True)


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


def test_the_catalog_lists_and_describes_what_ferryman_wrote(snowflake_config):
    cfg = snowflake_config
    schema = SourceSchema(stream="orders", columns={"orderId": "integer", "unitPrice": "numeric(12,2)"})
    _load(cfg, [_rec({"orderId": 1, "unitPrice": Decimal("9.50")})], schema)
    dest = _connect(cfg)
    try:
        assert cfg["schema"] in dest.list_namespaces()
        tables, cut = dest.list_tables(cfg["schema"])
        assert [(t.name, t.ferryman) for t in tables] == [("ORDERS", True)] and not cut
        assert dest.list_tables(cfg["schema"], prefix="X")[0] == []
        described = dest.describe_table(cfg["schema"], "ORDERS")
        assert described is not None
        assert [(c.name, c.type) for c in described.columns][:2] == [
            ("ORDER_ID", "NUMBER(38,0)"),
            ("UNIT_PRICE", "NUMBER(12,2)"),
        ]
        assert described.key == ["ORDER_ID"] and described.ferryman
        assert dest.describe_table(cfg["schema"], "NOPE") is None
    finally:
        dest.close()
