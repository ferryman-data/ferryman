from typing import Any

# The forms a PostgreSQL server writes a value in (COPY's text, under DateStyle ISO), which a
# destination's typed staging reads a batch's column by (records.Batch): each read by Arrow only
# once the whole column is in its form. Arrow's own parsers take more (0x10 as a whole number, 1e2
# as a decimal), and a value psycopg2 hands on as text (an infinite date, a year past 9999) is in
# none of them, so it is refused as its record is.
PG_WHOLE = r"^-?\d+$"
PG_DECIMAL = r"^-?\d+(\.\d+)?$"
PG_NUMBER = r"-?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?"
PG_FLOAT = f"^{PG_NUMBER}$"
PG_DATE = r"^\d{4}-\d\d-\d\d$"
PG_CLOCK = r"\d\d:\d\d:\d\d(\.\d{1,6})?"
PG_TIME = f"^{PG_CLOCK}$"
PG_DATETIME = rf"^\d{{4}}-\d\d-\d\d {PG_CLOCK}$"
PG_UUID = r"^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$"
# Bytes under bytea_output hex, which the source selects them in whatever its session's is.
PG_BYTES = r"^\\x([0-9a-fA-F]{2})*$"


def in_form(column: Any, form: str) -> Any:
    import pyarrow.compute as pc

    if not pc.all(pc.match_substring_regex(column, form), min_count=0).as_py():
        raise ValueError
    return column
