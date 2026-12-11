import pyarrow as pa
import pytest

from ferryman.connectors import server_text


def _text(values) -> pa.Array:
    return pa.array(values, pa.string())


@pytest.mark.parametrize(
    "form, values",
    [
        (server_text.PG_WHOLE, ["0", "-12", "9223372036854775807", None]),
        (server_text.PG_DECIMAL, ["0", "-0.10", "12345.6789"]),
        (server_text.PG_FLOAT, ["0.1", "-1e+22", "1e-07", "5", ".5"]),
        (server_text.PG_DATE, ["2024-02-29", "0001-01-01"]),
        (server_text.PG_TIME, ["12:34:56", "12:34:56.1", "24:00:00"]),
        (server_text.PG_DATETIME, ["2024-02-29 12:34:56", "2024-02-29 12:34:56.123456"]),
        (server_text.PG_UUID, ["a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11"]),
        (server_text.PG_BYTES, ["\\x", "\\x00ff"]),
    ],
)
def test_a_column_wholly_in_its_form_is_handed_back(form, values):
    column = _text(values)
    assert server_text.in_form(column, form) is column


@pytest.mark.parametrize(
    "form, value",
    [
        (server_text.PG_WHOLE, "0x10"),
        (server_text.PG_WHOLE, " 1"),
        (server_text.PG_WHOLE, "1\n"),
        (server_text.PG_DECIMAL, "1e2"),
        (server_text.PG_DECIMAL, "NaN"),
        (server_text.PG_FLOAT, "NaN"),
        (server_text.PG_DATE, "infinity"),
        (server_text.PG_DATE, "10000-01-01"),
        (server_text.PG_TIME, "12:34:56+02"),
        (server_text.PG_DATETIME, "2024-02-29T12:34:56"),
        (server_text.PG_DATETIME, "0044-03-15 00:00:00 BC"),
        (server_text.PG_BYTES, "\\x0"),
        (server_text.PG_BYTES, "00ff"),
    ],
)
def test_one_value_outside_the_form_refuses_the_column(form, value):
    with pytest.raises(ValueError):
        server_text.in_form(_text(["0", value]), form)
