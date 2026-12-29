import json
import uuid
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest

from ferryman.connectors.base import JsonText
from ferryman.connectors.json_values import _fit, _json_text, _json_type, _kind, _wider


@pytest.mark.parametrize(
    "value, pg_type",
    [
        (None, None),
        (True, "boolean"),
        (1, "bigint"),
        (1 << 63, "numeric"),
        (Decimal("1.5"), "numeric"),
        ("a", "text"),
        ([1], "jsonb"),
        ({"a": 1}, "jsonb"),
    ],
)
def test_a_json_value_is_typed_by_what_it_is(value, pg_type):
    assert _json_type(value) == pg_type


@pytest.mark.parametrize(
    "a, b, wider",
    [
        (None, "bigint", "bigint"),
        ("bigint", None, "bigint"),
        ("integer", "bigint", "bigint"),
        ("bigint", "numeric", "numeric"),
        ("numeric", "double precision", "numeric"),
        ("bigint", "double precision", "numeric"),
        ("real", "bigint", "numeric"),
        ("numeric(18,2)", "numeric(18,4)", "numeric"),
        ("integer", "double precision", "double precision"),
        ("smallint", "real", "double precision"),
        ("real", "double precision", "double precision"),
        ("bigint", "text", "text"),
        ("boolean", "jsonb", "text"),
    ],
)
def test_two_types_widen_to_one_that_holds_both(a, b, wider):
    assert _wider(a, b) == wider


def test_a_value_fits_its_type_or_says_it_doesnt():
    assert _fit(2, "bigint") == 2
    assert _fit(Decimal("0.1"), "numeric") == Decimal("0.1")
    assert _fit({"a": [1, Decimal("0.1")]}, "jsonb") == JsonText('{"a":[1,0.1]}')
    assert _fit(date(2026, 1, 2), "text") == "2026-01-02"
    with pytest.raises(ValueError):
        _fit("many", "bigint")
    with pytest.raises(ValueError):
        _fit(True, "bigint")


@pytest.mark.parametrize(
    "value, pg_type",
    [
        (Decimal("1.25"), "numeric(18,2)"),
        (Decimal("1.2500"), "numeric(18,2)"),
        (Decimal("-9999.99"), "numeric(6,2)"),
        (Decimal("0.0000"), "numeric(2,2)"),
        (Decimal("0E+5"), "numeric(1,0)"),
        (Decimal("1.2E+3"), "numeric(4,0)"),
        (Decimal("1200"), "numeric(2,-2)"),
        ((1 << 64) - 1, "numeric(20,0)"),
        (Decimal("NaN"), "numeric(18,2)"),
        (1 << 60, "double precision"),
        (7, "real"),
        (float("nan"), "real"),
        (float("inf"), "real"),
        (0.5, "real"),
        (Decimal("0.1"), "double precision"),
    ],
)
def test_a_number_its_type_holds_whole_is_passed_on_as_it_is(value, pg_type):
    assert repr(_fit(value, pg_type)) == repr(value)


@pytest.mark.parametrize(
    "value, pg_type",
    [
        (Decimal("1.2345"), "numeric(18,2)"),
        (Decimal("0.001"), "numeric(2,2)"),
        (float("inf"), "numeric(18,2)"),
        (Decimal("-Infinity"), "numeric(18,2)"),
        (Decimal("10000"), "numeric(6,2)"),
        (10000, "numeric(6,2)"),
        (Decimal("1250"), "numeric(2,-2)"),
        ((1 << 53) + 1, "double precision"),
        (10**400, "double precision"),
        (Decimal("0.12345678901234567890"), "double precision"),
        ((1 << 24) + 1, "real"),
        (0.1, "real"),
        (1e300, "real"),
    ],
)
def test_a_number_its_type_would_round_doesnt_fit(value, pg_type):
    with pytest.raises(ValueError):
        _fit(value, pg_type)


def test_a_double_in_a_numeric_column_is_the_number_it_is_written_as():
    assert _fit(0.1, "numeric") == Decimal("0.1") and _fit(123.0, "numeric") == 123
    assert _fit(1.25, "numeric(18,2)") == Decimal("1.25")
    assert _fit(float("-inf"), "numeric") == Decimal("-Infinity")


def test_a_value_with_no_json_form_is_text_without_quotes():
    assert _fit(uuid.UUID(int=1), "text") == "00000000-0000-0000-0000-000000000001"
    assert _fit(timedelta(hours=1), "text") == "1:00:00"
    assert _fit([uuid.UUID(int=1)], "jsonb") == JsonText('["00000000-0000-0000-0000-000000000001"]')


def test_json_text_keeps_decimals_exact_and_drops_nul():
    assert _json_text({"n": Decimal("0.1"), "s": "a\x00b", "x": None}) == '{"n":0.1,"s":"ab","x":null}'


@pytest.mark.parametrize(
    "value, kind",
    [
        (True, "true or false"),
        (7, "a whole number"),
        (1.5, "a decimal number"),
        (Decimal("1.5"), "a decimal number"),
        ("4111 1111 1111 1111", "text"),
        ({"a": 1}, "an object"),
        ([1], "a list"),
        (datetime(2026, 1, 1), "a timestamp"),
        (date(2026, 1, 1), "a date"),
        (time(1), "a time"),
        (b"\x00", "binary data"),
    ],
)
def test_an_error_names_the_kind_of_value_never_the_value(value, kind):
    assert _kind(value) == kind


HALF = json.loads('"ok \\ud83d"')


@pytest.mark.parametrize("value, pg_type", [(HALF, "text"), ([HALF], "jsonb"), ({HALF: 1}, "jsonb")])
def test_text_with_half_a_character_fits_no_column(value, pg_type):
    with pytest.raises(ValueError):
        _fit(value, pg_type)
    assert "half of a character" in _kind(HALF)
    assert _fit("ok \U0001f600", "text") == "ok \U0001f600"
