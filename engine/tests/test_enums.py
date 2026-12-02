from ferryman.enums import (
    ACTIVE_RUN_STATUSES,
    HELD_RUN_STATUSES,
    TERMINAL_RUN_STATUSES,
    Operation,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    WriteMode,
)


def test_operation_values():
    assert Operation.INSERT == "INSERT"
    assert Operation.UPDATE == "UPDATE"
    assert Operation.DELETE == "DELETE"
    assert Operation.TRUNCATE == "TRUNCATE"


def test_read_strategy_values():
    assert ReadStrategy.FULL_LOAD == "FULL_LOAD"
    assert ReadStrategy.INCREMENTAL == "INCREMENTAL"
    assert ReadStrategy.CDC == "CDC"
    assert ReadStrategy.CHANGE_TRACKING == "CHANGE_TRACKING"


def test_run_status_is_string():
    assert isinstance(RunStatus.QUEUED, str)
    assert RunStatus.QUEUED == "QUEUED"


def test_terminal_statuses():
    assert TERMINAL_RUN_STATUSES == frozenset(
        {
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
            RunStatus.CANCELED,
            RunStatus.CONFIG_ERROR,
        }
    )
    assert RunStatus.QUEUED not in TERMINAL_RUN_STATUSES


def test_config_error_is_terminal_and_not_active():
    assert RunStatus.CONFIG_ERROR == "CONFIG_ERROR"
    assert RunStatus.CONFIG_ERROR in TERMINAL_RUN_STATUSES
    assert RunStatus.CONFIG_ERROR not in ACTIVE_RUN_STATUSES


def test_active_statuses():
    assert ACTIVE_RUN_STATUSES == frozenset(
        {
            RunStatus.QUEUED,
            RunStatus.CLAIMED,
            RunStatus.RUNNING,
            RunStatus.STAGED,
            RunStatus.MERGING,
        }
    )
    assert RunStatus.SUCCEEDED not in ACTIVE_RUN_STATUSES


def test_write_mode_values():
    assert WriteMode.APPEND == "APPEND"
    assert WriteMode.MERGE == "MERGE"
    assert WriteMode.REPLACE == "REPLACE"


def test_schedule_type_no_cron():
    values = {s.value for s in ScheduleType}
    assert "CRON" not in values
    assert "SLA_DRIVEN" in values
    assert "FIXED_INTERVAL" in values
    assert "TIME_OF_DAY" in values
    assert "MANUAL" in values


def test_held_statuses_are_the_active_ones_a_worker_has_claimed():
    assert HELD_RUN_STATUSES == ACTIVE_RUN_STATUSES - {RunStatus.QUEUED}


def test_a_connection_is_active_paused_or_disabled():
    from ferryman.enums import ConnectionStatus

    assert {s.value for s in ConnectionStatus} == {"ACTIVE", "PAUSED", "DISABLED"}


def test_schema_change_kinds_are_the_names_runs_already_hold():
    from ferryman.enums import SchemaChangeKind

    assert {k.value for k in SchemaChangeKind} == {
        "added",
        "widened",
        "converted",
        "kept_as",
        "not_null_set",
        "not_null_dropped",
        "key_replaced",
        "no_longer_in_source",
    }
