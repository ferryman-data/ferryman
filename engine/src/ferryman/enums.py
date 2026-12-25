import enum


class Operation(str, enum.Enum):
    INSERT = "INSERT"
    UPDATE = "UPDATE"
    DELETE = "DELETE"
    TRUNCATE = "TRUNCATE"


class ReadStrategy(str, enum.Enum):
    FULL_LOAD = "FULL_LOAD"
    INCREMENTAL = "INCREMENTAL"
    CDC = "CDC"
    CHANGE_TRACKING = "CHANGE_TRACKING"


# The reads of a stream of changes from a saved position, deletes included: applied with
# apply_changes under MERGE, and a full snapshot first (a first run, a restart, a lost position).
CHANGE_READS = frozenset({ReadStrategy.CDC, ReadStrategy.CHANGE_TRACKING})


class WriteMode(str, enum.Enum):
    APPEND = "APPEND"
    MERGE = "MERGE"
    REPLACE = "REPLACE"


class DeleteStrategy(str, enum.Enum):
    HARD_DELETE = "HARD_DELETE"
    SOFT_DELETE = "SOFT_DELETE"
    IGNORE = "IGNORE"


class DiscoveryMode(str, enum.Enum):
    # How a source's discover() finds a stream's columns: as a run reads them; from a sample, for
    # setting a pipeline up (the wizard's schema request and the create check); or from what the
    # pipeline's last run saved (discovery_position), for the edit form.
    RUN = "RUN"
    SAMPLE = "SAMPLE"
    SAVED = "SAVED"


class TypeChangePolicy(str, enum.Enum):
    # What a run does when a source column's type changes in a way the destination column can't
    # take by widening: stop with a configuration error, or change the destination column.
    STOP = "STOP"
    REBUILD = "REBUILD"


class DataLossKind(str, enum.Enum):
    # How a destination's column holds less than the source's: a time's fractional seconds past
    # the digits it keeps are cut (SQL Server's 7 into 6), or a numeric with no declared scale is
    # rounded to the scale the destination gives it (18).
    FRACTION_CUT = "FRACTION_CUT"
    NUMERIC_ROUNDED = "NUMERIC_ROUNDED"


class UnverifiedKey(str, enum.Enum):
    # A pipeline key the source can't prove unique, as the person who accepted it said (#580): on a
    # table or view that declares no key, or in place of a key the table declares, which needs
    # pipelines:override_key.
    NO_SOURCE_KEY = "NO_SOURCE_KEY"
    REPLACES_SOURCE_KEY = "REPLACES_SOURCE_KEY"


class SchemaChangeKind(str, enum.Enum):
    # What preparing a destination did to one column of its table (SchemaChanges.changes), as a
    # run keeps it and the SPA words it (lib/schemaChanges.ts); NO_LONGER_IN_SOURCE is the
    # executor's, for a column that has just left the source.
    ADDED = "added"
    WIDENED = "widened"
    CONVERTED = "converted"
    KEPT_AS = "kept_as"
    NOT_NULL_SET = "not_null_set"
    NOT_NULL_DROPPED = "not_null_dropped"
    KEY_REPLACED = "key_replaced"
    NO_LONGER_IN_SOURCE = "no_longer_in_source"


class ScheduleType(str, enum.Enum):
    SLA_DRIVEN = "SLA_DRIVEN"
    FIXED_INTERVAL = "FIXED_INTERVAL"
    TIME_OF_DAY = "TIME_OF_DAY"
    MANUAL = "MANUAL"


class UserRole(str, enum.Enum):
    ADMIN = "ADMIN"
    MEMBER = "MEMBER"


class Theme(str, enum.Enum):
    # SYSTEM is a choice (follow the device), not the absence of one: an account that has
    # chosen nothing stores NULL.
    SYSTEM = "SYSTEM"
    LIGHT = "LIGHT"
    DARK = "DARK"


class Background(str, enum.Enum):
    # What the SPA draws behind its pages. An account that has chosen none stores NULL and is
    # shown WAVES.
    WAVES = "WAVES"
    BEAMS = "BEAMS"
    STILL = "STILL"
    BUBBLES = "BUBBLES"


class PipelineStatus(str, enum.Enum):
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    DISABLED = "DISABLED"


class ConnectionStatus(str, enum.Enum):
    # A connection's own state (#484). Not ACTIVE: nothing runs through it, whatever its pipelines'
    # own statuses say. DISABLED: no pipeline can be created on it either.
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    DISABLED = "DISABLED"


class RunStatus(str, enum.Enum):
    QUEUED = "QUEUED"
    CLAIMED = "CLAIMED"
    RUNNING = "RUNNING"
    STAGED = "STAGED"
    MERGING = "MERGING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELED = "CANCELED"
    CONFIG_ERROR = "CONFIG_ERROR"


TERMINAL_RUN_STATUSES = frozenset(
    {
        RunStatus.SUCCEEDED,
        RunStatus.FAILED,
        RunStatus.CANCELED,
        RunStatus.CONFIG_ERROR,
    }
)

ACTIVE_RUN_STATUSES = frozenset(
    {
        RunStatus.QUEUED,
        RunStatus.CLAIMED,
        RunStatus.RUNNING,
        RunStatus.STAGED,
        RunStatus.MERGING,
    }
)

# The active runs a worker has claimed: what a connection's limit counts. A queued run holds nothing.
HELD_RUN_STATUSES = ACTIVE_RUN_STATUSES - {RunStatus.QUEUED}


class CancelCause(str, enum.Enum):
    # What canceled a queued run that no person asked to cancel (api/queued.cancel_queued, and the
    # worker for a pause or a disable that came first). A job run reads it for its step
    # (jobs._pipeline_step): after a pause, an edit, a restart or a move the attempt is still owed;
    # Run now and a delete end it, and a disable fails the job run.
    PAUSE = "PAUSE"
    EDIT = "EDIT"
    RESTART = "RESTART"
    MOVE = "MOVE"
    RUN_NOW = "RUN_NOW"
    DELETE = "DELETE"
    DISABLE = "DISABLE"


class JobStatus(str, enum.Enum):
    # PAUSED stops a job's schedule; it can still be run by hand.
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"


class JobStepKind(str, enum.Enum):
    # What a job's step does: run one of the organization's pipelines, or run SQL on a
    # destination connection once the steps before it have succeeded.
    PIPELINE = "PIPELINE"
    SQL = "SQL"


class ParameterType(str, enum.Enum):
    # What a job's parameter holds (#582), and so what a SQL step's database reads it as.
    TEXT = "TEXT"
    INTEGER = "INTEGER"
    NUMBER = "NUMBER"
    DATE = "DATE"
    TIMESTAMP = "TIMESTAMP"
    BOOLEAN = "BOOLEAN"


class JobRunStatus(str, enum.Enum):
    # A job run is RUNNING from the moment it is queued: its steps are what wait and run.
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELED = "CANCELED"


TERMINAL_JOB_RUN_STATUSES = frozenset({JobRunStatus.SUCCEEDED, JobRunStatus.FAILED, JobRunStatus.CANCELED})

# A SQL step's run takes these of RunStatus only: it has no stages between claimed and done.
SQL_STEP_ACTIVE_STATUSES = frozenset({RunStatus.QUEUED, RunStatus.RUNNING})


class ProcessRole(str, enum.Enum):
    # The engine processes that report themselves in `processes`. The API serves the page that
    # reads them, so it has no row: a page can't say that the server drawing it is down.
    SCHEDULER = "SCHEDULER"
    WORKER = "WORKER"
