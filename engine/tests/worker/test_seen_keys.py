from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from ferryman.connectors.base import ExactDatetime
from ferryman.errors import PipelineConfigError
from ferryman.worker import seen_keys
from ferryman.worker.seen_keys import SeenKeys


def _seen(key=("id",)):
    return SeenKeys("orders_view", list(key))


def test_rows_with_their_own_keys_pass():
    seen = _seen()
    for i in range(5):
        seen.add({"id": i, "note": "same"})
    seen.flush()
    seen.close()


def test_a_second_row_with_a_key_already_read_ends_the_run():
    seen = _seen(("region", "id"))
    seen.add({"region": "eu", "id": 1})
    seen.add({"region": "us", "id": 1})
    seen.add({"region": "eu", "id": 1})
    with pytest.raises(PipelineConfigError) as refused:
        seen.flush()
    message = str(refused.value)
    assert "Two rows of orders_view have the same key (region, id)" in message
    # An alert's headline: it names the columns, never a row's values.
    assert "eu" not in message
    seen.close()


def test_a_duplicate_is_found_across_flushes(monkeypatch):
    monkeypatch.setattr(seen_keys, "_FLUSH_AT", 2)
    seen = _seen()
    for i in range(4):
        seen.add({"id": i})
    seen.add({"id": 0})
    with pytest.raises(PipelineConfigError, match="same key"):
        seen.add({"id": 9})
    seen.close()


def test_a_row_with_no_value_in_a_key_column_ends_the_run():
    seen = _seen(("region", "id"))
    with pytest.raises(PipelineConfigError, match="no value in the key column id"):
        seen.add({"region": "eu", "id": None})
    with pytest.raises(PipelineConfigError, match="no value in the key column region"):
        seen.add({"id": 1})
    seen.close()


def test_values_are_not_run_together_across_columns():
    seen = _seen(("a", "b"))
    seen.add({"a": "x", "b": "yz"})
    seen.add({"a": "xy", "b": "z"})
    seen.flush()
    seen.close()


@pytest.mark.parametrize(
    "one, other",
    [
        (Decimal("1.0"), Decimal("1.00")),
        (1, Decimal("1")),
        (
            datetime(2026, 1, 1, 12, tzinfo=timezone.utc),
            datetime(2026, 1, 1, 13, tzinfo=timezone(timedelta(hours=1))),
        ),
        (b"\x01", memoryview(b"\x01")),
        (Decimal("0"), Decimal("-0.00")),
        (0.0, -0.0),
        ([Decimal("1.0"), None], [Decimal("1.00"), None]),
        ([[1], [Decimal("2.50")]], ([Decimal("1")], [Decimal("2.5")])),
        (Decimal("12345678901234567890123456789012345678"), Decimal("12345678901234567890123456789012345678.0")),
    ],
)
def test_one_key_in_two_forms_is_one_key(one, other):
    # As the destination stores it: a numeric by value, an instant whatever its offset.
    seen = _seen()
    seen.add({"id": one})
    seen.add({"id": other})
    with pytest.raises(PipelineConfigError, match="same key"):
        seen.flush()
    seen.close()


@pytest.mark.parametrize(
    "one, other",
    [
        ("1", 1),
        ("a", "A"),
        (True, 1),
        (Decimal("NaN"), Decimal("1")),
        (["a", "b"], ["a,b"]),
        (["ab", "c"], ["a", "bc"]),
        ([None], [""]),
        ([[1], [2]], [[1, 2]]),
    ],
)
def test_values_that_only_look_alike_are_two_keys(one, other):
    seen = _seen()
    seen.add({"id": one})
    seen.add({"id": other})
    seen.flush()
    seen.close()


def test_a_time_with_more_digits_than_python_keeps_is_told_by_all_of_them():
    # SQL Server's datetime2(7): two values a tenth of a microsecond apart are two keys.
    def exact(text):
        value = ExactDatetime(2026, 1, 1, 0, 0, 0, 123456)
        value.text = text
        return value

    seen = _seen()
    seen.add({"id": exact("2026-01-01T00:00:00.1234561")})
    seen.add({"id": exact("2026-01-01T00:00:00.1234562")})
    seen.flush()
    seen.add({"id": exact("2026-01-01T00:00:00.1234561")})
    with pytest.raises(PipelineConfigError, match="same key"):
        seen.flush()
    seen.close()


def test_a_number_is_told_by_every_digit_it_has():
    # normalize() rounds to 28 digits unless told: two numeric(38) keys that differ past them
    # read as one, and a view with a real key stopped as a duplicate.
    seen = _seen()
    seen.add({"id": Decimal("12345678901234567890123456789012345671")})
    seen.add({"id": Decimal("12345678901234567890123456789012345672")})
    seen.add({"id": Decimal("1.2345678901234567890123456789012345671")})
    seen.add({"id": Decimal("1.2345678901234567890123456789012345672")})
    seen.flush()
    seen.close()


def _offset(text, hour, offset):
    value = ExactDatetime(2026, 1, 1, hour, 0, 0, 123456, timezone(timedelta(hours=offset)))
    value.text = text
    return value


def test_an_instant_with_more_digits_is_one_key_whatever_its_offset():
    # SQL Server's datetimeoffset(7): the same instant at two offsets is one key, and the
    # seventh digit still tells two instants apart.
    seen = _seen()
    seen.add({"id": _offset("2026-01-01T12:00:00.1234567+00:00", 12, 0)})
    seen.add({"id": _offset("2026-01-01T12:00:00.1234568+00:00", 12, 0)})
    seen.flush()
    seen.add({"id": _offset("2026-01-01T13:00:00.1234567+01:00", 13, 1)})
    with pytest.raises(PipelineConfigError, match="same key"):
        seen.flush()
    seen.close()


def test_an_instant_with_no_more_digits_is_the_plain_instant():
    seen = _seen()
    seen.add({"id": _offset("2026-01-01T12:00:00.1234560+00:00", 12, 0)})
    seen.add({"id": datetime(2026, 1, 1, 13, 0, 0, 123456, timezone(timedelta(hours=1)))})
    with pytest.raises(PipelineConfigError, match="same key"):
        seen.flush()
    seen.close()
