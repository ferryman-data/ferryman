import json
import logging
import sys

import pytest

from dataroute.logs import (
    JsonFormatter,
    TextFormatter,
    _context,
    _ContextFilter,
    bind_log_context,
    configure_logging,
    log_context,
)


def _record(message="run %s finished", args=("r1",), exc_info=None):
    record = logging.LogRecord("dataroute.worker", logging.INFO, __file__, 1, message, args, exc_info)
    _ContextFilter().filter(record)
    return record


def _exc_info():
    try:
        raise RuntimeError("connection reset")
    except RuntimeError:
        return sys.exc_info()


def test_a_json_line_has_the_message_level_logger_and_a_utc_time():
    entry = json.loads(JsonFormatter().format(_record()))
    assert entry["message"] == "run r1 finished"
    assert entry["level"] == "INFO"
    assert entry["logger"] == "dataroute.worker"
    assert entry["timestamp"].endswith("+00:00")


def test_a_json_line_carries_the_bound_context_as_fields():
    with log_context(worker_id="w-1", run_id="r1"):
        entry = json.loads(JsonFormatter().format(_record()))
    assert (entry["worker_id"], entry["run_id"]) == ("w-1", "r1")


def test_a_json_line_carries_the_traceback_in_one_field():
    entry = json.loads(JsonFormatter().format(_record(exc_info=_exc_info())))
    assert "RuntimeError: connection reset" in entry["exception"]


def test_a_text_line_puts_the_context_on_the_message_line_before_any_traceback():
    with log_context(run_id="r1"):
        lines = TextFormatter().format(_record(exc_info=_exc_info())).splitlines()
    assert lines[0].endswith("run r1 finished [run_id=r1]")
    assert lines[-1] == "RuntimeError: connection reset"


def test_a_text_line_without_context_has_no_brackets():
    assert not TextFormatter().format(_record()).endswith("]")


def test_leaving_a_binding_drops_what_was_bound_inside_it():
    with log_context(worker_id="w-1"):
        with log_context(run_id="r1"):
            bind_log_context(pipeline_id="p1")
            assert _context.get() == {"worker_id": "w-1", "run_id": "r1", "pipeline_id": "p1"}
        # The next run must not inherit this one's ids.
        assert _context.get() == {"worker_id": "w-1"}
    assert _context.get() == {}


def test_none_is_not_bound():
    with log_context(run_id=None, worker_id="w-1"):
        assert _context.get() == {"worker_id": "w-1"}


@pytest.fixture
def root_logger():
    root = logging.getLogger()
    saved = root.handlers[:], root.level, sys.excepthook
    yield root
    root.handlers[:], level, sys.excepthook = saved
    root.setLevel(level)


def test_configured_json_logging_writes_one_json_object_per_line(root_logger, capsys):
    configure_logging("json")
    with log_context(run_id="r1"):
        logging.getLogger("dataroute.test").info("staged %d rows", 3)
    (line,) = capsys.readouterr().err.splitlines()
    entry = json.loads(line)
    assert (entry["message"], entry["run_id"]) == ("staged 3 rows", "r1")


def test_configure_logging_replaces_the_root_handlers(root_logger):
    root_logger.addHandler(logging.NullHandler())
    configure_logging("text")
    assert len(root_logger.handlers) == 1
    assert isinstance(root_logger.handlers[0].formatter, TextFormatter)
    assert root_logger.level == logging.INFO


def test_an_uncaught_exception_is_one_json_line(root_logger, capsys):
    configure_logging("json")
    sys.excepthook(*_exc_info())
    (line,) = capsys.readouterr().err.splitlines()
    entry = json.loads(line)
    assert entry["level"] == "CRITICAL"
    assert entry["exception"].endswith("RuntimeError: connection reset")
