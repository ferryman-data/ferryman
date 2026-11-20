import re

# A source name as Snowflake's own convention writes it (#423): upper snake case, which can be
# queried without quotes. The SPA has the same rule (web/src/lib/names.ts), kept in step by the
# cases in web/src/lib/names.contract.json, which tests/connectors/test_names.py writes.

# A lower-case letter or a digit before an upper-case one: orderId, address2Line.
_CASE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
# The end of an acronym: the last capital of a run before a lower-case letter, HTTPServer.
_ACRONYM = re.compile(r"(?<=[A-Z])(?=[A-Z][a-z])")
# Any run of characters that aren't an ASCII letter or digit: a space, a hyphen, a dot, an
# underscore.
_OTHER = re.compile(r"[^A-Za-z0-9]+")


def upper_snake(name: str) -> str | None:
    # None when the name has no such form: Snowflake's unquoted names are ASCII (measured: an
    # unquoted PRÉNOM is a syntax error), and a name of nothing but separators has no words.
    if not name.isascii():
        return None
    words = _OTHER.sub("_", _ACRONYM.sub("_", _CASE.sub("_", name))).strip("_")
    if not words:
        return None
    out = words.upper()
    return f"_{out}" if out[0].isdigit() else out
