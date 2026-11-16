import contextlib
import json
import logging
import sys
from collections.abc import Iterator
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Literal

LogFormat = Literal["text", "json"]

# Fields every log line carries while they are bound: the worker's id for its whole life, a
# run's id and pipeline's id while it executes. A ContextVar, so a thread started inside the
# binding with copy_context() (the claim heartbeat) carries them too.
_context: ContextVar[dict[str, str]] = ContextVar("ferryman_log_context", default={})  # noqa: B039 (never mutated: each set makes a new dict)


@contextlib.contextmanager
def log_context(**fields: object) -> Iterator[None]:
    token = _context.set({**_context.get(), **_strings(fields)})
    try:
        yield
    finally:
        # Also drops whatever bind_log_context added inside, so nothing leaks to the next run.
        _context.reset(token)


def bind_log_context(**fields: object) -> None:
    _context.set({**_context.get(), **_strings(fields)})


def _strings(fields: dict[str, object]) -> dict[str, str]:
    return {k: str(v) for k, v in fields.items() if v is not None}


class _ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.ferryman_context = _context.get()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            **getattr(record, "ferryman_context", {}),
        }
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)


class TextFormatter(logging.Formatter):
    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)
        context = getattr(record, "ferryman_context", {})
        if not context:
            return line
        # The context goes before any traceback, on the message's own line.
        first, sep, rest = line.partition("\n")
        pairs = " ".join(f"{k}={v}" for k, v in context.items())
        return f"{first} [{pairs}]{sep}{rest}"


def configure_logging(fmt: LogFormat) -> None:
    handler = logging.StreamHandler()
    handler.addFilter(_ContextFilter())
    handler.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    # A crash (the database unreachable at startup) otherwise printed a bare multi-line
    # traceback, which a log collector splits into one entry per line.
    sys.excepthook = _log_uncaught


def _log_uncaught(exc_type, exc, tb) -> None:
    logging.getLogger("ferryman").critical("Unhandled exception", exc_info=(exc_type, exc, tb))
