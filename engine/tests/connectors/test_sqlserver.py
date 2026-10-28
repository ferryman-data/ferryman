import struct
from datetime import datetime, timedelta, timezone

import pytest

from dataroute.connectors.sqlserver import (
    _access_token,
    _build_connection_string,
    _datetimeoffset,
    _qi,
)
from dataroute.errors import PipelineConfigError


def test_connection_string_explicit():
    cs = _build_connection_string(
        {
            "server": "h.database.windows.net",
            "port": 1433,
            "database": "db",
            "user": "u",
            "password": "p",
            "encrypt": "yes",
            "trust_server_certificate": "no",
            "odbc_driver": "ODBC Driver 18 for SQL Server",
        }
    )
    assert "DRIVER={ODBC Driver 18 for SQL Server}" in cs
    assert "SERVER={h.database.windows.net,1433}" in cs
    assert "DATABASE={db}" in cs
    assert "UID={u}" in cs
    assert "PWD={p}" in cs
    assert "Encrypt=yes" in cs
    assert "TrustServerCertificate=no" in cs


@pytest.mark.parametrize("driver", ["/tmp/evil.so", "FreeTDS", "ODBC Driver 18 for SQL Server;X=1"])
def test_connection_string_refuses_a_driver_outside_the_allow_list(driver):
    # M-03: unixODBC treats DRIVER={/path} as a shared library and loads it, inside the
    # API process for /test, /streams and /schema.
    with pytest.raises(PipelineConfigError, match="odbc_driver"):
        _build_connection_string(
            {"server": "h", "database": "db", "user": "u", "password": "p", "odbc_driver": driver}
        )


@pytest.mark.parametrize("key", ["encrypt", "trust_server_certificate"])
@pytest.mark.parametrize("value", ["yes;Driver={/tmp/evil.so}", "no;Encrypt=no", "maybe", "", None, True])
def test_connection_string_refuses_tls_flags_outside_yes_no(key, value):
    # Like odbc_driver, these are interpolated unquoted and /test connects stored configs
    # without re-validating them: a value could carry keywords that switch TLS off or
    # override DRIVER.
    with pytest.raises(PipelineConfigError, match=key):
        _build_connection_string(
            {"server": "h", "database": "db", "user": "u", "password": "p", key: value}
        )


def _keywords(cs: str) -> list[tuple[str, str]]:
    # ODBC connection-string tokenizer: a {braced} value may hold ';' and '=', with '}}'
    # standing for a literal '}'.
    out, i = [], 0
    while i < len(cs):
        key, _, rest = cs[i:].partition("=")
        i += len(key) + 1
        if cs[i:i + 1] == "{":
            j, value = i + 1, ""
            while True:
                if cs[j] == "}" and cs[j + 1:j + 2] == "}":
                    value, j = value + "}", j + 2
                elif cs[j] == "}":
                    break
                else:
                    value, j = value + cs[j], j + 1
            i = j + 2
        else:
            value = cs[i:].split(";", 1)[0]
            i += len(value) + 1
        out.append((key, value))
    return out


@pytest.mark.parametrize("password", [
    "Data;Route!Pass123",
    "p;TrustServerCertificate=yes;Encrypt=no",
    "has}brace{and=equals",
])
def test_connection_string_values_cannot_inject_keywords(password):
    # M-04: an unbraced PWD=p;TrustServerCertificate=yes turned the password's tail into
    # connection keywords (and any ';' broke the login).
    cs = _build_connection_string(
        {"server": "h", "database": "d;b", "user": "u=x", "password": password}
    )
    pairs = _keywords(cs)
    assert dict(pairs)["PWD"] == password
    assert dict(pairs)["DATABASE"] == "d;b"
    assert dict(pairs)["UID"] == "u=x"
    assert [k for k, _ in pairs].count("TrustServerCertificate") == 1
    assert dict(pairs)["TrustServerCertificate"] == "no"


def test_signing_in_with_a_token_leaves_uid_and_pwd_out():
    # The driver refuses UID or PWD beside an access token.
    cs = _build_connection_string({"server": "prod.database.windows.net", "database": "app"}, by_token=True)
    assert "UID=" not in cs and "PWD=" not in cs
    assert "Encrypt=yes;" in cs and "TrustServerCertificate=no;" in cs


def test_the_access_token_is_its_length_then_utf16le():
    packed = _access_token("eyJ0")
    assert packed == (8).to_bytes(4, "little") + "eyJ0".encode("utf-16-le")


def test_connection_string_defaults():
    cs = _build_connection_string({"server": "h", "database": "db", "user": "u", "password": "p"})
    assert "SERVER={h,1433}" in cs  # default port
    assert "Encrypt=yes" in cs  # Azure requires encryption
    assert "DRIVER={ODBC Driver 18 for SQL Server}" in cs  # default driver


def test_identifiers_are_bracket_quoted_with_a_bracket_doubled():
    assert _qi("a]b") == "[a]]b]"


def test_a_datetimeoffset_keeps_its_offset_and_microseconds():
    raw = struct.pack("<6hI2h", 2026, 1, 2, 3, 4, 5, 123_456_789, -5, -30)
    assert _datetimeoffset(raw) == datetime(
        2026, 1, 2, 3, 4, 5, 123_456, timezone(-timedelta(hours=5, minutes=30))
    )
