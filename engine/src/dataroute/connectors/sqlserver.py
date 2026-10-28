import struct
from datetime import datetime, timedelta, timezone

from dataroute.connectors.endpoints import CONNECT_TIMEOUT_SECONDS
from dataroute.errors import PipelineConfigError

# Connecting to SQL Server / Azure SQL, shared by the source and the destination.

_DEFAULT_DRIVER = "ODBC Driver 18 for SQL Server"
# unixODBC treats DRIVER={/some/path} as a shared library to load, so a free-text driver let
# any user make the API process load any file on the host. Microsoft's drivers only.
_ALLOWED_DRIVERS = (_DEFAULT_DRIVER, "ODBC Driver 17 for SQL Server")


def _qi(ident: str) -> str:
    # T-SQL bracket-quote: escape a literal ] as ]].
    return "[" + ident.replace("]", "]]") + "]"


def _braced(value) -> str:
    # ODBC brace quoting: inside {...} a ';' or '=' is data, and '}' is written '}}'.
    # Unbraced, a password like "p;TrustServerCertificate=yes" became connection keywords.
    return "{" + str(value).replace("}", "}}") + "}"


# msodbcsql.h's SQL_COPT_SS_ACCESS_TOKEN (SQL_COPT_SS_BASE + 56): a Microsoft Entra token to sign
# in with, set before connecting.
_SQL_COPT_SS_ACCESS_TOKEN = 1256


def _access_token(token: str) -> bytes:
    # The driver's ACCESSTOKEN: a 4-byte length, then the token as UTF-16-LE, no terminator.
    data = token.encode("utf-16-le")
    return struct.pack(f"<I{len(data)}s", len(data), data)


def _build_connection_string(config: dict, *, by_token: bool = False) -> str:
    # Checked here as well as in config_schema: /test connects a stored config without
    # re-validating it.
    driver = config.get("odbc_driver", _DEFAULT_DRIVER)
    if driver not in _ALLOWED_DRIVERS:
        raise PipelineConfigError(
            f"odbc_driver must be one of {list(_ALLOWED_DRIVERS)}, not {driver!r}"
        )
    flags = {}
    for key, default in (("encrypt", "yes"), ("trust_server_certificate", "no")):
        value = config.get(key, default)
        if value not in ("yes", "no"):
            raise PipelineConfigError(f"{key} must be 'yes' or 'no', not {value!r}")
        flags[key] = value
    server = f"{config['server']},{config.get('port', 1433)}"
    parts = [
        f"DRIVER={{{driver}}}",
        f"SERVER={_braced(server)}",
        f"DATABASE={_braced(config['database'])}",
    ]
    # Signing in with a token, the driver refuses UID and PWD alongside it.
    if not by_token:
        parts += [f"UID={_braced(config['user'])}", f"PWD={_braced(config.get('password', ''))}"]
    parts += [
        f"Encrypt={flags['encrypt']}",
        f"TrustServerCertificate={flags['trust_server_certificate']}",
    ]
    return ";".join(parts) + ";"


_SQL_SS_TIMESTAMPOFFSET = -155


def _datetimeoffset(raw: bytes) -> datetime:
    # pyodbc has no decoder for datetimeoffset (ODBC type -155) and fails the whole fetch;
    # the driver hands over SQL_SS_TIMESTAMPOFFSET_STRUCT: year, month, day, hour, minute,
    # second (shorts), fraction in nanoseconds (uint), timezone hour/minute (shorts).
    year, month, day, hour, minute, second, nanos, tz_h, tz_m = struct.unpack("<6hI2h", raw)
    tz = timezone(timedelta(hours=tz_h, minutes=tz_m))
    return datetime(year, month, day, hour, minute, second, nanos // 1000, tz)



def open_connection(config: dict, cloud_token: str | None):
    import pyodbc  # lazy: the native driver lives in the worker image, not every host

    # Off before the process's first connection, which is where it takes effect: unixODBC's
    # pool doesn't tell access tokens apart, so a pooled connection signed in as one identity
    # could be handed to a connect with another's token.
    pyodbc.pooling = False
    by_token = cloud_token is not None
    token = {"attrs_before": {_SQL_COPT_SS_ACCESS_TOKEN: _access_token(cloud_token)}} if by_token else {}
    conn = pyodbc.connect(
        _build_connection_string(config, by_token=by_token), timeout=CONNECT_TIMEOUT_SECONDS, **token
    )
    conn.add_output_converter(_SQL_SS_TIMESTAMPOFFSET, _datetimeoffset)
    return conn
