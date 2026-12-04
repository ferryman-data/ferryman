import struct
from datetime import datetime, timedelta, timezone

import pytest

from ferryman.connectors.sqlserver import (
    _access_token,
    _build_connection_string,
    _datetimeoffset,
    _qi,
    _Token,
)
from ferryman.errors import PipelineConfigError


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
        _build_connection_string({"server": "h", "database": "db", "user": "u", "password": "p", "odbc_driver": driver})


@pytest.mark.parametrize("key", ["encrypt", "trust_server_certificate"])
@pytest.mark.parametrize("value", ["yes;Driver={/tmp/evil.so}", "no;Encrypt=no", "maybe", "", None, True])
def test_connection_string_refuses_tls_flags_outside_yes_no(key, value):
    # Like odbc_driver, these are interpolated unquoted and /test connects stored configs
    # without re-validating them: a value could carry keywords that switch TLS off or
    # override DRIVER.
    with pytest.raises(PipelineConfigError, match=key):
        _build_connection_string({"server": "h", "database": "db", "user": "u", "password": "p", key: value})


def _keywords(cs: str) -> list[tuple[str, str]]:
    # ODBC connection-string tokenizer: a {braced} value may hold ';' and '=', with '}}'
    # standing for a literal '}'.
    out, i = [], 0
    while i < len(cs):
        key, _, rest = cs[i:].partition("=")
        i += len(key) + 1
        if cs[i : i + 1] == "{":
            j, value = i + 1, ""
            while True:
                if cs[j] == "}" and cs[j + 1 : j + 2] == "}":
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


@pytest.mark.parametrize(
    "password",
    [
        "Data;Route!Pass123",
        "p;TrustServerCertificate=yes;Encrypt=no",
        "has}brace{and=equals",
    ],
)
def test_connection_string_values_cannot_inject_keywords(password):
    # M-04: an unbraced PWD=p;TrustServerCertificate=yes turned the password's tail into
    # connection keywords (and any ';' broke the login).
    cs = _build_connection_string({"server": "h", "database": "d;b", "user": "u=x", "password": password})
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


def test_the_bulk_copy_connection_names_no_driver_and_checks_it_all_the_same():
    # mssql-python carries its own driver and refuses a DRIVER keyword.
    config = {"server": "h", "database": "d;b", "user": "u=x", "password": "p;Encrypt=no"}
    pairs = _keywords(_build_connection_string(config, driver=False))
    assert [k for k, _ in pairs] == ["SERVER", "DATABASE", "UID", "PWD", "Encrypt", "TrustServerCertificate"]
    assert dict(pairs)["PWD"] == "p;Encrypt=no" and dict(pairs)["Encrypt"] == "yes"
    with pytest.raises(PipelineConfigError, match="odbc_driver must be one of"):
        _build_connection_string({**config, "odbc_driver": "/tmp/evil.so"}, driver=False)


def _jwt(expires: datetime) -> str:
    import base64
    import json

    claims = base64.urlsafe_b64encode(json.dumps({"exp": int(expires.timestamp())}).encode()).decode().rstrip("=")
    return f"e30.{claims}.sig"


def test_a_bulk_copy_signs_in_with_the_token_it_was_given_until_it_nears_its_end():
    now = datetime.now(timezone.utc)
    fresh, later = _jwt(now + timedelta(minutes=30)), _jwt(now + timedelta(minutes=90))
    made = []
    provider = _Token(fresh, lambda: (made.append(1), later)[1])
    given = provider.get_token("https://database.windows.net/.default")
    assert (given.token, given.expires_on, made) == (fresh, int((now + timedelta(minutes=30)).timestamp()), [])


def test_a_bulk_copy_gets_a_new_token_five_minutes_before_the_old_one_ends():
    # A copy signs in again each time, so a run longer than a token lasts needs the next one.
    now = datetime.now(timezone.utc)
    ending, later = _jwt(now + timedelta(minutes=4)), _jwt(now + timedelta(minutes=64))
    made = []
    provider = _Token(ending, lambda: (made.append(1), later)[1])
    assert [provider.get_token("scope").token, provider.get_token("scope").token] == [later, later]
    assert made == [1]


def test_a_token_that_cannot_be_renewed_or_read_is_given_as_it_is():
    assert _Token(_jwt(datetime.now(timezone.utc) - timedelta(minutes=1)), None).get_token("s").expires_on is not None
    opaque = _Token("not-a-jwt", lambda: "never")
    assert (opaque.get_token("s").token, opaque.get_token("s").expires_on) == ("not-a-jwt", None)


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
    assert _datetimeoffset(raw) == datetime(2026, 1, 2, 3, 4, 5, 123_456, timezone(-timedelta(hours=5, minutes=30)))


_RACE = """
import sys, threading, time
import pyodbc
from ferryman.connectors.sqlserver import GuardedCursor, _build_connection_string

pyodbc.pooling = False
config = {"server": sys.argv[1], "port": int(sys.argv[2]), "database": "tempdb", "user": "sa",
          "password": sys.argv[3], "encrypt": "no", "trust_server_certificate": "yes"}
conn = pyodbc.connect(_build_connection_string(config), autocommit=True)
lock, last, stop = threading.Lock(), [None], time.monotonic() + float(sys.argv[4])

def run():
    while time.monotonic() < stop:
        last[0] = cur = GuardedCursor(conn.cursor(), lock)
        try:
            cur.execute("WAITFOR DELAY '00:00:00.020'")
        except pyodbc.Error:
            pass
        finally:
            cur.close()

thread = threading.Thread(target=run)
thread.start()
seen = None
while thread.is_alive():
    cur = last[0]
    if cur is not None and cur is not seen:
        seen = cur
        try:
            cur.cancel()
        except pyodbc.Error:
            pass
thread.join()
"""


def test_a_cancel_and_a_close_from_two_threads_never_overlap(mssql_config):
    # The heartbeat cancels from its thread while the run's waits in a statement, which wakes and
    # closes its cursor. SQLCancel and SQLFreeHandle on one statement handle at once crashed the
    # process (SIGSEGV, #442's CI); without the guard this loop crashes within seconds, every time.
    # In a process of its own, so a crash fails the test rather than ending the run.
    # Each cursor is canceled once, as the heartbeat cancels: cancels in a tight loop crash in
    # unixODBC itself, whose SQLCancel frees the statement's errors while execute reads them (#459).
    import subprocess
    import sys

    from tests.connectors.conftest import _MSSQL_PASSWORD

    done = subprocess.run(
        [sys.executable, "-c", _RACE, mssql_config["server"], str(mssql_config["port"]), _MSSQL_PASSWORD, "5"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr[-2000:]


def test_a_guarded_cursor_cancels_until_it_is_closed():
    # Without pyodbc (the engine job has no driver): a cancel after the close does nothing.
    import threading
    from unittest.mock import MagicMock

    from ferryman.connectors.sqlserver import GuardedCursor

    raw = MagicMock()
    cur = GuardedCursor(raw, threading.Lock())
    cur.fast_executemany = True
    cur.cancel()
    cur.close()
    cur.cancel()
    assert raw.fast_executemany is True
    raw.cancel.assert_called_once()
    raw.close.assert_called_once()
