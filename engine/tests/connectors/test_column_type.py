import pytest

from ferryman.connectors import delta_destination
from ferryman.connectors.column_type import MAX_TYPE_LENGTH, parse
from ferryman.connectors.destinations import azure_sql, postgres, snowflake


def test_a_built_in_type_is_read_into_its_parts():
    t = parse("character varying(20)")
    assert (t.name, t.params, t.zone, t.array) == ("character varying", (20,), None, False)
    assert t.kind("character varying") and not t.named("character varying")
    assert t.length == 20

    t = parse("timestamp(3) with time zone")
    assert (t.name, t.params, t.zone) == ("timestamp", (3,), "with")
    assert t.timestamp and t.zoned and t.fraction == 3
    assert t.spelled == "timestamp with time zone"

    t = parse("time without time zone")
    assert t.time and not t.zoned and t.fraction == 6

    t = parse("double precision")
    assert t.named("double precision") and t.fraction is None and t.decimal is None


def test_a_numeric_declares_its_precision_and_a_signed_scale():
    assert parse("numeric").decimal is None
    assert parse("numeric(10)").decimal == (10, 0)
    assert parse("numeric(10,2)").decimal == (10, 2)
    assert parse("decimal(5,-2)").decimal == (5, -2)
    assert parse("numeric(10,2)").numeric and not parse("numeric(10,2)").integer


def test_case_and_spaces_between_the_parts_dont_matter():
    assert parse("  NUMERIC (10, 2) ") == parse("numeric (10, 2)")
    assert parse("NUMERIC (10, 2)").decimal == (10, 2)
    assert parse("Timestamp  (3)  With Time Zone").zoned


def test_an_array_is_its_elements_type():
    t = parse("timestamp with time zone[]")
    assert t.array and not t.timestamp and t.fraction is None
    assert t.element.timestamp and t.element.zoned and t.element.text == "timestamp with time zone"
    assert parse("integer[]").element.integer and not parse("integer[]").integer
    assert parse("mood[]").array


@pytest.mark.parametrize(
    "text",
    [
        "numeric_kind",
        "timestamp_kind",
        "time_slot",
        "character_class",
        "public.numeric",
        '"char"',
        "integer; DROP TABLE x",
        "integer\n",
        "numeric(10,2) NOT NULL",
        "integer" + " " * MAX_TYPE_LENGTH,
        "",
    ],
)
def test_text_that_isnt_a_built_in_types_shape_has_no_name(text):
    t = parse(text)
    assert t.name == ""
    assert not (t.numeric or t.integer or t.timestamp or t.time or t.json)
    assert t.fraction is None


@pytest.mark.parametrize("custom", ["numeric_kind", "timestamp_kind", "time_slot", "character_class"])
def test_a_type_named_like_a_built_in_one_is_written_as_text_on_every_destination(custom):
    # Each destination once read a type by how its name began: an enum named numeric_kind became
    # a NUMBER(38,18), and every value of it failed to convert.
    import pyarrow as pa

    assert snowflake._target_type(custom) == "VARCHAR"
    assert azure_sql._target_type(custom) == "nvarchar(max)"
    assert delta_destination._delta_type(custom) == pa.string()
    assert postgres._ddl_type(custom) == "text"
    for destination in (
        snowflake.SnowflakeDestination,
        azure_sql.AzureSqlDestination,
        delta_destination.DeltaDestination,
        postgres.PostgresDestination,
    ):
        assert destination.lossy_columns({"c": custom}, []) == []


def test_a_numeric_rounded_before_the_point_keeps_its_whole_digits_on_every_destination():
    # numeric(5,-2) holds up to 9999900. SQL Server and Delta read the scale without its sign and
    # made decimal(5,2), which holds no value past 999.99.
    import pyarrow as pa

    assert snowflake._target_type("numeric(5,-2)") == "NUMBER(7,0)"
    assert azure_sql._target_type("numeric(5,-2)") == "decimal(7,0)"
    assert delta_destination._delta_type("numeric(5,-2)") == pa.decimal128(7, 0)
    assert azure_sql._target_type("numeric(38,-3)") == "decimal(38,0)"
    assert delta_destination._delta_type("numeric(38,-3)") == pa.decimal128(38, 0)
    assert azure_sql.AzureSqlDestination.lossy_columns({"c": "numeric(5,-2)"}, []) == []
    assert delta_destination.DeltaDestination.lossy_columns({"c": "numeric(5,-2)"}, []) == []
