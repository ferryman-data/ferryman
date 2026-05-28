from dataroute.enums import (
    ReadStrategy, WriteMode, DeleteStrategy,
    ScheduleType, PipelineStatus, RunStatus,
)


def test_read_strategy_values():
    assert ReadStrategy.FULL_LOAD == "FULL_LOAD"
    assert ReadStrategy.INCREMENTAL == "INCREMENTAL"
    assert ReadStrategy.CDC == "CDC"
    assert ReadStrategy.CHANGE_TRACKING == "CHANGE_TRACKING"


def test_run_status_is_string():
    assert isinstance(RunStatus.QUEUED, str)
    assert RunStatus.QUEUED == "QUEUED"


def test_terminal_statuses():
    terminal = {RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED}
    assert RunStatus.QUEUED not in terminal
    assert RunStatus.SUCCEEDED in terminal


def test_write_mode_values():
    assert WriteMode.APPEND == "APPEND"
    assert WriteMode.MERGE == "MERGE"
    assert WriteMode.REPLACE == "REPLACE"


def test_schedule_type_no_cron():
    values = {s.value for s in ScheduleType}
    assert "CRON" not in values
    assert "SLA_DRIVEN" in values
    assert "FIXED_INTERVAL" in values
    assert "MANUAL" in values
