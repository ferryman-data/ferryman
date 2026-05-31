import hashlib
import json
from datetime import datetime, date, timezone, timedelta
from decimal import Decimal

from dataroute.records import (
    Record,
    compute_record_key,
    compute_content_hash,
    normalize_value,
)


def test_record_operation_defaults_none():
    r = Record(
        stream="s", data={"id": 1}, extracted_at=datetime.now(timezone.utc),
        record_key="k", content_hash="h",
    )
    assert r.operation is None


def test_record_key_single_pk():
    data = {"id": 1, "name": "Alice", "age": 30}
    key = compute_record_key(data, ["id"])
    expected = hashlib.sha256(
        json.dumps({"id": 1}, sort_keys=True).encode()
    ).hexdigest()
    assert key == expected


def test_record_key_composite_pk_sorted():
    data = {"tenant_id": "abc", "id": 1, "name": "Alice"}
    key = compute_record_key(data, ["id", "tenant_id"])
    # PK columns sorted: id, tenant_id
    expected = hashlib.sha256(
        json.dumps({"id": 1, "tenant_id": "abc"}, sort_keys=True).encode()
    ).hexdigest()
    assert key == expected


def test_content_hash_excludes_pk_columns():
    data = {"id": 1, "name": "Alice", "age": 30}
    h = compute_content_hash(data, ["id"])
    canonical = {"age": 30, "name": "Alice"}
    expected = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()
    assert h == expected


def test_content_hash_excludes_none_values():
    data = {"id": 1, "name": "Alice", "email": None}
    h = compute_content_hash(data, ["id"])
    canonical = {"name": "Alice"}
    expected = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()
    assert h == expected


def test_content_hash_includes_empty_string():
    data = {"id": 1, "name": "", "email": None}
    h = compute_content_hash(data, ["id"])
    canonical = {"name": ""}
    expected = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()
    assert h == expected


def test_content_hash_stable_across_column_order():
    data1 = {"id": 1, "b": "x", "a": "y"}
    data2 = {"id": 1, "a": "y", "b": "x"}
    assert compute_content_hash(data1, ["id"]) == compute_content_hash(data2, ["id"])


def test_normalize_bool_before_int():
    assert normalize_value(True) == "true"
    assert normalize_value(False) == "false"


def test_normalize_int():
    assert normalize_value(42) == 42


def test_normalize_float_whole_number():
    assert normalize_value(1.0) == 1
    assert normalize_value(2.0) == 2


def test_normalize_float_fractional():
    assert normalize_value(1.5) == round(1.5, 10)


def test_normalize_decimal():
    assert normalize_value(Decimal("1.50")) == "1.5"
    assert normalize_value(Decimal("100")) == "1E+2"


def test_normalize_datetime_with_tz():
    dt = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone(timedelta(hours=5)))
    result = normalize_value(dt)
    assert result == "2024-01-01T07:00:00+00:00"


def test_normalize_datetime_naive():
    dt = datetime(2024, 1, 1, 12, 0, 0)
    assert normalize_value(dt) == "2024-01-01T12:00:00"


def test_normalize_date():
    d = date(2024, 6, 15)
    assert normalize_value(d) == "2024-06-15"


def test_normalize_string_passthrough():
    assert normalize_value("hello") == "hello"


def test_record_key_with_datetime_pk():
    dt_aware = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone(timedelta(hours=5)))
    dt_utc = datetime(2024, 1, 1, 7, 0, 0, tzinfo=timezone.utc)
    # Same point in time, different timezone representations — should produce the same key
    key1 = compute_record_key({"id": dt_aware}, ["id"])
    key2 = compute_record_key({"id": dt_utc}, ["id"])
    assert key1 == key2


def test_record_dataclass_fields():
    now = datetime.now(timezone.utc)
    r = Record(
        stream="users",
        data={"id": 1, "name": "Alice"},
        extracted_at=now,
        record_key="abc123",
        content_hash="def456",
    )
    assert r.stream == "users"
    assert r.data == {"id": 1, "name": "Alice"}
    assert r.extracted_at == now
    assert r.record_key == "abc123"
    assert r.content_hash == "def456"
