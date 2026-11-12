import uuid
from datetime import date, datetime, time, timezone
from decimal import Decimal

from ferryman.connectors.destinations.postgres import _copy_field


def test_none_is_null_token():
    assert _copy_field(None, "scalar") == "\\N"


def test_bool():
    assert _copy_field(True, "scalar") == "t"
    assert _copy_field(False, "scalar") == "f"


def test_numbers():
    assert _copy_field(42, "scalar") == "42"
    assert _copy_field(Decimal("1.50"), "scalar") == "1.50"


def test_str_is_passed_through():
    assert _copy_field("hello", "scalar") == "hello"


def test_str_special_chars_escaped():
    assert _copy_field("a\tb\nc\\d", "scalar") == "a\\tb\\nc\\\\d"


def test_datetime_isoformat():
    dt = datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert _copy_field(dt, "scalar") == "2024-01-02T03:04:05+00:00"
    assert _copy_field(date(2024, 1, 2), "scalar") == "2024-01-02"
    assert _copy_field(time(3, 4, 5), "scalar") == "03:04:05"


def test_uuid():
    u = uuid.UUID("12345678-1234-5678-1234-567812345678")
    assert _copy_field(u, "scalar") == "12345678-1234-5678-1234-567812345678"


def test_bytes_hex_escaped():
    # b"hi" -> \x6869 -> backslash escaped -> \\x6869
    assert _copy_field(b"hi", "scalar") == "\\\\x6869"
    assert _copy_field(memoryview(b"hi"), "scalar") == "\\\\x6869"


def test_json_object():
    assert _copy_field({"a": 1}, "json") == '{"a": 1}'


def test_json_array_value():
    # a list bound for a json column serializes as JSON, not an array literal
    assert _copy_field([1, 2, 3], "json") == "[1, 2, 3]"


def test_int_array_literal():
    assert _copy_field([1, 2, 3], "array") == "{1,2,3}"


def test_text_array_quotes_elements():
    assert _copy_field(["a", "b"], "array") == '{"a","b"}'


def test_text_array_with_comma_and_quote_and_backslash():
    # internal: "a,b" -> "a,b" ; 'x"y' -> "x\"y" ; 'p\\q' -> "p\\q"
    # then the whole literal is field-escaped (backslashes doubled)
    assert _copy_field(["a,b", 'x"y', "p\\q"], "array") == '{"a,b","x\\\\"y","p\\\\\\\\q"}'


def test_array_null_element():
    assert _copy_field([1, None, 3], "array") == "{1,NULL,3}"


def test_container_on_scalar_column_falls_back_to_json():
    assert _copy_field({"a": 1}, "scalar") == '{"a": 1}'


def test_datetime_array_element():
    dt = datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert _copy_field([dt], "array") == '{"2024-01-02T03:04:05+00:00"}'


def test_uuid_array_element():
    u = uuid.UUID("12345678-1234-5678-1234-567812345678")
    assert _copy_field([u], "array") == '{"12345678-1234-5678-1234-567812345678"}'


def test_json_text_is_written_verbatim():
    # Already-serialized JSON (wal2json's rendering, or the source's typecaster) must not be
    # json.dumps'ed again: that stored '"{\"a\": 1}"', a JSON string, instead of an object.
    from ferryman.connectors.base import JsonText

    assert _copy_field(JsonText('{"a": 1}'), "json") == '{"a": 1}'
    assert _copy_field(JsonText('"hello"'), "json") == '"hello"'
    assert _copy_field(JsonText('{"n": 1.10}'), "json") == '{"n": 1.10}'


def test_json_text_array_elements():
    from ferryman.connectors.base import JsonText

    assert _copy_field([JsonText('{"k": "v"}'), JsonText("[1, 2]")], "array") == (
        '{"{\\\\"k\\\\": \\\\"v\\\\"}","[1, 2]"}'
    )


def test_a_nul_character_is_dropped_from_text():
    # Postgres text cannot hold U+0000: COPY aborts the whole load ("invalid byte sequence
    # for encoding UTF8: 0x00"), and a retry hits the same row again.
    assert _copy_field("a\x00b", "scalar") == "ab"
    assert _copy_field("\x00", "scalar") == ""


def test_a_nul_character_is_dropped_inside_array_elements():
    assert _copy_field(["x\x00y", "z"], "array") == '{"xy","z"}'


def test_a_nul_character_is_dropped_inside_json_strings_and_keys():
    # json.dumps writes it as the escape \u0000, which jsonb rejects.
    assert _copy_field({"k\x00": ["a\x00b"]}, "json") == '{"k": ["ab"]}'


def test_a_psycopg2_range_is_refused_not_written_as_python_renders_it():
    # #326: str() of one is "[1, None)", which no range type parses back.
    import pytest
    from psycopg2.extras import NumericRange

    from ferryman.connectors.base import ServerText
    from ferryman.connectors.destinations.postgres import _copy_field

    with pytest.raises(TypeError, match="staged as its source's text"):
        _copy_field(NumericRange(1, None), "scalar")
    assert _copy_field(ServerText("[1,)"), "scalar") == "[1,)"
