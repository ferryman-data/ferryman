import unicodedata
import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    StringConstraints,
    TypeAdapter,
    computed_field,
    model_validator,
)

from ferryman.db.models.pipeline import DEFAULT_MAX_RETRIES, DEFAULT_RETRY_DELAY_SECONDS
from ferryman.enums import Background, DataLossKind, ParameterType, Theme, UnverifiedKey
from ferryman.parameters import MAX_PARAMETERS, NAME_PATTERN, canonical


def _no_nul(value: str) -> str:
    # Postgres refuses one in a string, which nothing catches (a 500).
    if "\x00" in value:
        raise ValueError("must not contain a NUL character")
    return value


# An email is stored and looked up trimmed and lowercase, so Bob@Example.com and
# bob@example.com are one user (users.email is unique only exactly).
# Bounded as Email is: a longer one names no user, and the sign-in limit keeps each as a key.
SignInEmail = Annotated[
    str, StringConstraints(strip_whitespace=True, to_lower=True, max_length=320), AfterValidator(_no_nul)
]
# A password offered, bounded as NewPassword is: a longer one matches no stored password.
OfferedPassword = Annotated[str, Field(max_length=1024)]
# A shape check, not full validation (that needs email-validator): it stops empty and
# obviously unusable addresses. Logins are by email alone, so a user can't be created
# without one that works.
Email = Annotated[
    str,
    StringConstraints(strip_whitespace=True, to_lower=True, min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+$"),
    AfterValidator(_no_nul),
]


def _no_control(value: str) -> str:
    # A NUL in a string parameter is refused by psycopg2, which nothing catches (a 500), and no
    # name has a use for a tab or a line break.
    if any(unicodedata.category(c) == "Cc" for c in value):
        raise ValueError("must not contain control characters")
    return value


def _no_nul_or_none(value: str | None) -> str | None:
    return value if value is None else _no_nul(value)


# Text a caller types into a list's filter, a query parameter: Postgres refuses a NUL in a string
# (a 500), and SQLite, under the tests, takes it.
FilterText = AfterValidator(_no_nul_or_none)


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be blank")
    return value


# A name is stored trimmed. Blank once trimmed, or longer than its column, it is refused here:
# Postgres answered a name past its column with a 500, and SQLite, under the tests, with nothing.
Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255), AfterValidator(_no_control)
]
ShortName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100), AfterValidator(_no_control)
]
RoleName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60), AfterValidator(_no_control)
]
# The source's and the destination's own names (a table, a column, a schema) are never trimmed:
# a space is part of one. Blank, unbounded or holding a control character, they name nothing.
Stream = Annotated[str, Field(min_length=1, max_length=255), AfterValidator(_no_control)]
ColumnName = Annotated[
    str, Field(min_length=1, max_length=255), AfterValidator(_not_blank), AfterValidator(_no_control)
]
Namespace = Annotated[str, Field(min_length=1, max_length=255), AfterValidator(_not_blank), AfterValidator(_no_control)]
# A column's type as a connector names it (canonical or the destination's own), sent back in an
# acknowledgement as the server gave it.
TypeName = Annotated[str, Field(min_length=1, max_length=200), AfterValidator(_no_control)]
# For a column named inside read_config, which is a dict: strict, so 5 is not a name.
COLUMN_NAME = TypeAdapter(ColumnName)
TeamName = RoleName
RoleDescription = Annotated[str, Field(max_length=255), AfterValidator(_no_nul)]
# Every pipeline list returns it.
Description = Annotated[str, Field(max_length=2000), AfterValidator(_no_nul)]


class LoginRequest(BaseModel):
    email: SignInEmail
    password: OfferedPassword


class SignInMethods(BaseModel):
    # What the sign-in page offers. "limited": a password works only for the accounts kept for
    # when the provider is down, which are never named here.
    password: Literal["all", "limited"]
    # The provider's name for the button, or null when single sign-on isn't set up.
    sso: str | None


NewPassword = Annotated[str, Field(min_length=8, max_length=1024)]
# A run's time limit: at least a minute (it is checked once per heartbeat, every 30 s by
# default) and at most 30 days. Strict, so "3600" is refused rather than coerced.
RunTimeout = Annotated[int, Field(strict=True, ge=60, le=30 * 86_400)]
# The most rows one INCREMENTAL run reads (Pipeline.max_rows_per_run).
RowCap = Annotated[int, Field(strict=True, ge=1, le=2**31 - 1)]
# How often a failed run is retried, and the wait before the first retry, which doubles with each
# attempt; api/pipelines._check_retries bounds the last wait. web/src/lib/schedule.ts keeps the same.
MaxRetries = Annotated[int, Field(strict=True, ge=0, le=10)]
# A connection's limit on runs at once (run_limits); the SPA's MAX_CONCURRENT_RUNS is the same bound.
MaxConcurrentRuns = Annotated[int, Field(strict=True, ge=1, le=1000)]
RetryDelay = Annotated[int, Field(strict=True, ge=1, le=3600)]


class UserCreate(BaseModel):
    email: Email
    password: NewPassword
    role: str = "MEMBER"


class PasswordReset(BaseModel):
    password: NewPassword


class MeUpdate(BaseModel):
    # The account's display preferences: one or both, and what is left out is left as it is.
    theme: Theme | None = None
    background: Background | None = None
    # Only for a theme, and only for an account that has chosen none: the SPA offering up a
    # browser's own choice, which must never replace one the account made meanwhile.
    if_unset: bool = False
    # Whose page is asking, when it says: a session another tab has since signed in to as
    # someone else is refused. It only refuses, never chooses: the account is the session's.
    account_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _names_a_preference(self) -> "MeUpdate":
        if self.theme is None and self.background is None:
            raise ValueError("Give a theme or a background.")
        if self.if_unset and self.theme is None:
            raise ValueError("if_unset goes with a theme.")
        return self


class OwnPasswordChange(BaseModel):
    current_password: OfferedPassword
    new_password: NewPassword


class RoleChange(BaseModel):
    role: str


class UserOut(BaseModel):
    id: uuid.UUID
    email: str
    tenant_id: uuid.UUID
    # ADMIN, MEMBER or a custom role's id; role_name is what to show.
    role: str
    role_name: str

    model_config = {"from_attributes": True}


class MeOut(UserOut):
    # The signed-in user's own view: the SPA shows the organization (the tenant) by name.
    tenant_name: str
    # What this user may do; the SPA hides what it can't, the API refuses it regardless.
    permissions: list[str]
    # The theme the account chose, or null when it has chosen none.
    theme: Theme | None
    # The background the account chose, or null when it has chosen none.
    background: Background | None
    # The version this deployment runs (ferryman.VERSION), which the SPA shows in its sidebar:
    # here, so only someone signed in is told it, and the SPA carries no copy of its own.
    version: str


class OrganizationUpdate(BaseModel):
    name: Name


class OrganizationOut(BaseModel):
    id: uuid.UUID
    name: str


ConnectionRole = Literal["source", "destination"]


class _Restrictable(BaseModel):
    # access_roles is refused, never ignored: a body that restricted with it would otherwise save
    # with no restriction at all.
    @model_validator(mode="before")
    @classmethod
    def _no_access_roles(cls, data):
        if isinstance(data, dict) and "access_roles" in data:
            raise ValueError("access_roles is not a field: restrict with access_teams, a list of team ids")
        return data


class ConnectionCreate(_Restrictable):
    name: Name
    # What pipelines may do with it: read from it, write to it, or both, as its connector allows.
    roles: list[ConnectionRole] = Field(min_length=1)
    connector: str
    config: dict
    # Teams whose members, besides an Admin, may use it; None is everyone with connections:use.
    access_teams: list[str] | None = None
    # A cloud credential to sign in with instead of a password.
    cloud_credential_id: uuid.UUID | None = None
    # The most runs that read or write through it at one time; None is no limit.
    max_concurrent_runs: MaxConcurrentRuns | None = None


class ConnectionCheck(BaseModel):
    # What a save would send, to be checked and not saved (#288): a new connection's body, or an
    # edit's with the connection it edits.
    connection_id: uuid.UUID | None = None
    # Needed for a new connection; an edit keeps its connector.
    connector: str | None = None
    # Needed for a new connection; omitted on an edit keeps the stored roles.
    roles: list[ConnectionRole] | None = Field(default=None, min_length=1)
    config: dict
    cloud_credential_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _a_new_one_names_itself(self) -> "ConnectionCheck":
        if self.connection_id is None and (self.connector is None or self.roles is None):
            raise ValueError("A new connection's check needs its connector and roles")
        return self


class ConnectionUpdate(_Restrictable):
    name: Name
    config: dict  # the connector is immutable; secret fields may be kv: refs (kept) or plaintext
    # Omitted keeps the stored roles; a role pipelines use can't be taken away.
    roles: list[ConnectionRole] | None = Field(default=None, min_length=1)
    # Omitted keeps the stored list; an explicit null opens the connection to everyone again.
    access_teams: list[str] | None = None
    # Omitted keeps the stored credential; an explicit null signs in with a password again.
    cloud_credential_id: uuid.UUID | None = None
    # Omitted keeps the stored limit; an explicit null lifts it.
    max_concurrent_runs: MaxConcurrentRuns | None = None
    # The pipelines the user confirmed this change restarts, from its dry run: when sent, a save
    # that would restart any others is refused, so nothing restarts unnamed. Never stored.
    confirmed_restarts: list[uuid.UUID] | None = None


class ConnectionCredentialOut(BaseModel):
    # A cloud credential as a connection shows it: which one, never its settings.
    id: str
    name: str
    provider: str


class ConnectionStoreSecretOut(BaseModel):
    # A secret setting read from a secret store: which setting, which store and which secret.
    # The store's name is None once the store is gone.
    setting: str
    store_id: str
    store_name: str | None
    secret: str


class ConnectionPipelineOut(BaseModel):
    id: str
    name: str


class ConnectionOut(BaseModel):
    id: str
    name: str
    roles: list[ConnectionRole]
    connector: str
    config: dict  # x-secret values are references (kv:, or store: for a secret store), never plaintext
    # Opaque: equal for connections that reach one database. Compare it, never read it.
    database_key: str
    # Where it points, from the settings its connector names: the first database setting (host,
    # server, account) and the namespace it sets. None when unset or the connector says nothing.
    server: str | None = None
    namespace: str | None = None
    access_teams: list[str] | None
    max_concurrent_runs: int | None = None
    # ACTIVE, PAUSED or DISABLED: its own state, changed only by its four actions (#484).
    status: str = "ACTIVE"
    cloud_credential: ConnectionCredentialOut | None
    store_secrets: list[ConnectionStoreSecretOut] = []
    usable: bool  # whether the caller may use it (connection_access.can_use)
    # The pipelines that read or write through it, by name. None when they were not looked up:
    # the caller may not see pipelines (pipelines:view). Never read None as "none use it".
    pipelines: list[ConnectionPipelineOut] | None = None


class RestartedPipelineOut(BaseModel):
    id: str
    name: str
    ends: list[ConnectionRole]  # which of its ends the change moves
    drops_slot: bool  # a CDC source: its replication slot on the old server is dropped
    deletes_missing: bool  # CDC with HARD_DELETE: the destination loses rows the new source lacks


class ConnectionUpdatedOut(ConnectionOut):
    # The pipelines the change moved to another place, restarted from the beginning, and what
    # couldn't be cleaned up after them (a replication slot on the old server). A dry run says
    # what it would restart and saves nothing.
    restarted: list[RestartedPipelineOut]
    warnings: list[str]


class AccessTeamOut(BaseModel):
    key: str
    name: str


# A lineage column a pipeline may write to its table (#451): `_run_id` and `_first_seen_at`.
LineageColumn = Literal["run_id", "first_seen_at"]


class _PipelineSpec(BaseModel):
    # What create and pre-flight both take, in one place: a field added for create alone was one
    # pre-flight ignored, passing a body create then refused (#134, #271).
    source_connection_id: uuid.UUID
    destination_connection_id: uuid.UUID
    read_strategy: str
    write_mode: str
    delete_strategy: str
    primary_key_columns: list[ColumnName]
    # The caller accepts a key the source can't prove unique (#580): rows that share it are merged
    # into one. NO_SOURCE_KEY on a table or view that declares none; REPLACES_SOURCE_KEY in place
    # of a key the table declares, which needs pipelines:override_key. Saved with who and when.
    accept_unverified_key: UnverifiedKey | None = None
    read_config: dict | None = None
    target_config: dict | None = None
    # What a run does when a source column's type changes incompatibly: STOP or REBUILD.
    type_change: str = "STOP"
    # The lineage columns the pipeline writes (#451): none unless asked for.
    lineage_columns: list[LineageColumn] = Field(default_factory=list, max_length=2)
    schedule_config: dict | None = None
    # None: the deployment's default (FERRYMAN_RUN_TIMEOUT_SECONDS).
    run_timeout_seconds: RunTimeout | None = None
    # INCREMENTAL only; None: no cap.
    max_rows_per_run: RowCap | None = None
    # Not sent is the default, null is refused.
    max_retries: MaxRetries = DEFAULT_MAX_RETRIES
    retry_delay_seconds: RetryDelay = DEFAULT_RETRY_DELAY_SECONDS


class PipelineValidateRequest(_PipelineSpec):
    # With a stream, pre-flight also connects to the source and runs the worker's checks
    # (table exists, cursor column, unique key, CDC server settings).
    stream: Stream | None = None
    # Checked as create checks it when sent; the wizard asks before the schedule is chosen.
    schedule_type: str | None = None
    # The existing pipeline these settings are for (#425): the table it already writes is then
    # not taken by another. Nothing else of it is read.
    pipeline_id: uuid.UUID | None = None


class DataLoss(BaseModel):
    # A column the destination holds less of than the source has (#264): a time's fractional
    # digits cut, or a numeric rounded. `key`: it is in the pipeline's key, where two source rows
    # differing only in what is lost become one row.
    column: ColumnName
    kind: DataLossKind
    from_type: TypeName = Field(alias="from")
    to_type: TypeName = Field(alias="to")
    key: bool

    model_config = {"populate_by_name": True}


class DataLossAcknowledgedOut(DataLoss):
    by: str  # the user's email or the key's name
    at: datetime


class UnverifiedKeyOut(BaseModel):
    # A key somebody accepted though the source can't prove it unique (#580).
    kind: UnverifiedKey
    columns: list[str]
    by: str  # the user's email or the key's name
    at: datetime


class PipelineCreate(_PipelineSpec):
    name: Name
    description: Description | None = None
    stream: Stream
    schedule_type: str
    # The losses pre-flight named (ValidationOut.data_loss) that the caller accepts, saved with
    # who and when. Not checked against the source, which create doesn't read: a run records any
    # loss none of them names, and the pipeline's page asks for it.
    acknowledged_data_loss: list[DataLoss] = Field(default_factory=list, max_length=1000)


class DataLossAcknowledgement(BaseModel):
    # Exactly the pipeline's data_loss_unacknowledged, as the caller saw it: a run that found
    # another meanwhile refuses it (409), so nothing is accepted unseen.
    losses: list[DataLoss] = Field(min_length=1, max_length=1000)


class PipelineUpdate(BaseModel):
    # Every field optional: the service uses exclude_unset so "not sent" differs from
    # "explicitly null". Status is deliberately absent. The route (connections, stream, target)
    # is declared only so the service can refuse a change to it (#512): undeclared, pydantic
    # dropped it and the edit answered 200 having changed nothing.
    name: Name | None = None
    source_connection_id: uuid.UUID | None = None
    destination_connection_id: uuid.UUID | None = None
    stream: Stream | None = None
    target_config: dict | None = None
    description: Description | None = None
    read_strategy: str | None = None
    write_mode: str | None = None
    delete_strategy: str | None = None
    primary_key_columns: list[ColumnName] | None = None
    # Accepts the key as create does; explicit null takes the acceptance back. Not sent, a stored
    # acceptance stays while the key's columns do.
    accept_unverified_key: UnverifiedKey | None = None
    read_config: dict | None = None
    type_change: str | None = None
    lineage_columns: list[LineageColumn] | None = Field(default=None, max_length=2)
    schedule_type: str | None = None
    schedule_config: dict | None = None
    # Explicit null goes back to the deployment's default.
    run_timeout_seconds: RunTimeout | None = None
    # Explicit null removes the cap.
    max_rows_per_run: RowCap | None = None
    max_retries: MaxRetries | None = None
    retry_delay_seconds: RetryDelay | None = None
    # The losses pre-flight named for this edit that the caller accepts, saved with who and when
    # as create saves its own: not checked against the source, which an edit doesn't read.
    acknowledged_data_loss: list[DataLoss] | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _no_null_for_required_fields(self):
        # None here means "not sent"; an explicit null for a field the pipeline can't be
        # without is a client error (schedule_type: null was a 500).
        nulled = sorted(f for f in self.model_fields_set & _UPDATE_REQUIRED if getattr(self, f) is None)
        if nulled:
            raise ValueError(f"cannot be null: {', '.join(nulled)}")
        return self


_UPDATE_REQUIRED = frozenset(
    {
        "name",
        "read_strategy",
        "write_mode",
        "delete_strategy",
        "primary_key_columns",
        "schedule_type",
        "max_retries",
        "retry_delay_seconds",
    }
)


class LastRunOut(BaseModel):
    id: str
    status: str
    queued_at: str | None
    completed_at: str | None


class HeldByOut(BaseModel):
    connection_id: str
    connection_name: str
    # PAUSED or DISABLED.
    state: str


class NextRunOut(BaseModel):
    at: str
    attempt: int
    # scheduled, retry, or continue: the next part of a capped read.
    kind: str


class BackfillOut(BaseModel):
    rows: int
    since: str | None = None


class PlaceOut(BaseModel):
    namespace: str | None
    table: str
    # What joins the two when shown (the connector's namespace_separator).
    separator: str = "."


class RestartOut(BaseModel):
    # Where the next run starts instead of the last checkpoint: "start", or "run" (an incremental
    # rewind to that run's watermark, copied in).
    from_: Literal["start", "run"] = Field(alias="from", serialization_alias="from")
    run_id: str | None = None
    cursor_column: str | None = None
    # As the watermark was stored: a string for dates, decimals and the like, a number for an
    # integer or float cursor.
    cursor_value: int | float | str | None = None
    completed_at: str | None = None
    set_at: str
    # "connection": set because the pipeline's connection moved (#130), and kept until a run
    # succeeds: neither cancelable nor replaceable by a run from the old place. "table": set
    # because a delete that did not finish may have dropped the destination table, and kept the same.
    because: Literal["connection", "table"] | None = None

    model_config = {"populate_by_name": True}

    # Digit for digit, as RestartPointOut's.
    @computed_field  # type: ignore[prop-decorator]
    @property
    def cursor_text(self) -> str | None:
        return None if self.cursor_value is None else str(self.cursor_value)


class RestartRequest(BaseModel):
    from_: Literal["start", "run"] = Field(alias="from")
    run_id: uuid.UUID | None = None


class RestartPointOut(BaseModel):
    # One watermark, the run a restart from it names, and how many later runs left it unchanged.
    run_id: uuid.UUID
    completed_at: datetime | None
    cursor_value: int | float | str
    # The watermark as text, digit for digit: a client reading JSON numbers rounds a bigint past
    # 2^53, and the dialog shows this.
    cursor_text: str
    later_runs: int


class PipelineOut(BaseModel):
    id: str
    name: str
    description: str | None
    created_at: str | None = None
    source_connection_id: str
    destination_connection_id: str
    # The connections' connector keys ("postgres"), for the UI's product icons.
    source_connector: str | None = None
    destination_connector: str | None = None
    # Their names, so a page names the route without listing connections, which pipelines:view
    # doesn't imply (#138).
    source_connection_name: str | None = None
    destination_connection_name: str | None = None
    # Whether the caller may change or run it: the use of both its connections. Worked out where
    # a pipeline is read; an action's own answer leaves it true, having just been allowed.
    usable: bool = True
    stream: str
    read_strategy: str
    write_mode: str
    delete_strategy: str
    primary_key_columns: list[str]
    # Set while the key is one somebody accepted unproved; null for a key nobody had to accept.
    unverified_key: UnverifiedKeyOut | None = None
    read_config: dict | None
    target_config: dict | None = None
    schedule_type: str
    schedule_config: dict | None
    run_timeout_seconds: int | None = None
    max_rows_per_run: int | None = None
    max_retries: int
    retry_delay_seconds: int
    # While capped runs are part-way through what there is to read: rows so far and since when.
    backfill: BackfillOut | None = None
    type_change: str = "STOP"
    # The destination's columns the source no longer has, as the latest run found them.
    columns_not_in_source: list[str] = []
    # The lineage columns it writes (#451), and Ferryman's own columns its table keeps that it no
    # longer writes (a lineage column turned off, `_deleted_at` after soft deletes), as the latest
    # run found them.
    lineage_columns: list[str] = []
    columns_not_written: list[str] = []
    # What the destination holds less of than the source (#264): accepted, with who and when, and
    # found by the latest run with nobody's acceptance.
    data_loss_acknowledged: list[DataLossAcknowledgedOut] = []
    data_loss_unacknowledged: list[DataLoss] = []
    status: str
    last_run: LastRunOut | None = None
    next_run: NextRunOut | None = None
    # The connection that holds it, when one of its two is paused or disabled (#484): nothing
    # runs for it, though its own status says nothing of that. Null when neither is.
    held_by: HeldByOut | None = None
    reads_from: PlaceOut | None = None
    writes_to: PlaceOut | None = None
    restart: RestartOut | None = None
    # The job it is a step of (#213), which then runs it in its order; null when it is in none.
    job: "JobRefOut | None" = None


class JobRefOut(BaseModel):
    id: str
    name: str


class RunPage(BaseModel):
    items: list["RunOut"]
    total: int


class SchemaChangeEventOut(BaseModel):
    id: str
    changed_at: str
    # Null once the run that made the changes is deleted.
    run_id: str | None
    changes: list[dict]


class SchemaChangePage(BaseModel):
    items: list[SchemaChangeEventOut]
    total: int


class WaitingOnOut(BaseModel):
    # The connection is null for a caller who may not see pipelines; the reason is always given.
    connection_id: str | None
    connection_name: str | None
    # The connection's limit on runs at once, when that is the reason; else null.
    limit: int | None
    # limit | paused | disabled: the connection is full, or held (#484).
    reason: str


class RunOut(BaseModel):
    id: str
    pipeline_id: str
    # So a list of runs names each one's pipeline without listing pipelines, which runs:view
    # doesn't imply (#138).
    pipeline_name: str
    status: str
    attempt: int
    # None when the run's attempt is past the pipeline's current limit (its retries lowered since).
    max_attempts: int | None
    # FAILED runs only: exhausted | retried | pending | superseded | inactive | held (its retry waits
    # for a paused or disabled connection).
    retry: str | None
    next_attempt_at: str | None
    # A QUEUED run that is due and held back by a connection's limit on runs at once; else None.
    waiting_on: WaitingOnOut | None = None
    scheduled_for: str | None
    worker_id: str | None
    queued_at: str | None
    # When a worker took the run. None on a run no worker has taken, or taken before this was kept.
    claimed_at: str | None = None
    started_at: str | None
    staged_at: str | None
    completed_at: str | None
    # Of the time before staged_at: getting rows from the source, and writing them to staging.
    # None on a run that has not staged, or that ran before these were recorded.
    read_seconds: float | None = None
    stage_seconds: float | None = None
    records_extracted: int
    records_written: int
    records_skipped: int
    # None for runs from before these were recorded, and until a run succeeds.
    records_inserted: int | None
    records_updated: int | None
    records_deleted: int | None
    error_message: str | None
    checkpoint_data: dict | None
    # What the run changed in the destination table: {column, change, from?, to?, kept_as?}.
    schema_changes: list[dict] | None = None
    # What the source said of the stream's size as the run read it (a Cosmos DB container's
    # documents, size in kilobytes and partitions), its own estimates; null when it said nothing.
    source_stats: dict | None = None
    # The job run it was a step of (#213), and that job; null for a run of the pipeline's own.
    job_run_id: str | None = None
    job: JobRefOut | None = None


class FlowPipelineOut(BaseModel):
    id: str
    name: str
    status: str
    held_by: HeldByOut | None = None
    # The job it is a step of, which is what runs it; null for a pipeline on its own schedule.
    job: JobRefOut | None = None
    last_run: LastRunOut | None = None
    source_connection_id: str
    source_connection_name: str | None = None
    source_connector: str | None = None
    destination_connection_id: str
    destination_connection_name: str | None = None
    destination_connector: str | None = None
    reads_from: PlaceOut
    writes_to: PlaceOut
    # Successful runs queued in the window, and the rows they read.
    succeeded_runs: int
    rows: int


class DataFlowOut(BaseModel):
    window: Literal["24h", "7d", "30d"]
    since: str
    # Set when the run history kept starts inside the window: besides each pipeline's latest runs,
    # which retention keeps whatever their age, no run before it is kept, so rows moved before it
    # may be missing from the totals.
    history_from: str | None
    pipelines: list[FlowPipelineOut]


class ProcessWorkOut(BaseModel):
    kind: Literal["pipeline", "sql_step"]
    # The pipeline run's id, or the SQL step attempt's.
    run_id: str
    status: str
    since: str | None
    pipeline_id: str | None
    pipeline_name: str | None
    job_id: str | None
    job_name: str | None
    job_run_id: str | None
    step_name: str | None


class ProcessOut(BaseModel):
    id: str
    role: Literal["SCHEDULER", "WORKER"]
    name: str
    version: str
    started_at: str
    last_seen_at: str
    # False once it has missed its heartbeats (ProcessesOut.silent_after_seconds).
    responding: bool
    # The process's own resident memory and the CPU it used since its last heartbeat, as a share
    # of one core, as of last_seen_at; null where the process could not read one.
    memory_bytes: int | None
    cpu_percent: float | None
    # A scheduler's own account of its loop, as of last_seen_at; null for a worker.
    last_tick_at: str | None
    tick_seconds: float | None
    tick_errors: int | None
    # What a worker holds now, read from the runs it claimed; empty for a scheduler.
    work: list[ProcessWorkOut]


class ProcessQueueOut(BaseModel):
    # Runs a worker could claim now: due, and not held back by a connection's limit or pause.
    waiting: int
    oldest_waiting_since: str | None
    running: int
    sql_steps_waiting: int
    sql_steps_running: int
    alerts_pending: int
    oldest_pending_alert_since: str | None


class ProcessesOut(BaseModel):
    # The database's clock when this was read: ages on the page are measured from it.
    checked_at: str
    silent_after_seconds: int
    processes: list[ProcessOut]
    queue: ProcessQueueOut


class QueueWaitHourOut(BaseModel):
    # The hour's start, the pipeline runs a worker started in it, and how long they had waited to
    # be started: the middle wait and the longest. Both None for an hour in which none started.
    at: str
    runs: int
    median_seconds: float | None
    max_seconds: float | None


class QueueWaitOut(BaseModel):
    checked_at: str
    hours: list[QueueWaitHourOut]


class RunStatsOut(BaseModel):
    succeeded_runs: int
    records_read: int
    records_inserted: int
    records_updated: int
    records_deleted: int
    # The oldest successful run counted; run retention purges older ones.
    counted_since: str | None
    # When the change counts start: older successful runs count towards records_read only.
    changes_counted_since: str | None


class RunCountBucketOut(BaseModel):
    # The bar's start, and the runs queued in it by how each stands now: `failed` counts
    # CONFIG_ERROR too, `active` every run not yet ended.
    at: str
    succeeded: int
    failed: int
    canceled: int
    active: int


class RunCountsOut(BaseModel):
    checked_at: str
    window: str
    # Where the window begins: the first bar's start.
    since: str
    bucket_seconds: int
    # When the organization's newest run was queued, in the window or not; None before any run.
    latest_run_at: str | None
    succeeded: int
    failed: int
    canceled: int
    active: int
    buckets: list[RunCountBucketOut]


class EnumOption(BaseModel):
    value: str
    description: str


class CatalogOptionsOut(BaseModel):
    read_strategies: list[EnumOption]
    write_modes: list[EnumOption]
    delete_strategies: list[EnumOption]
    type_change_policies: list[EnumOption]
    schedule_types: list[EnumOption]
    run_statuses: list[EnumOption]
    constraints: dict
    # What a pipeline with no time limit of its own gets, for the UI to show.
    run_timeout_default_seconds: int


class NamespaceOut(BaseModel):
    key: str
    label: str
    default: str | None = None
    creatable: bool | None = None
    separator: str = "."


class CatalogConnectorOut(BaseModel):
    # Sources carry supported_strategies, destinations the other two; the route drops the
    # ones that don't apply (response_model_exclude_none). A connector that is both a source and
    # a destination has a third entry, role "both": the settings of a connection that is both.
    name: str
    display_name: str
    role: Literal["source", "destination", "both"]
    config_schema: dict
    supported_strategies: list[str] | None = None
    namespace: NamespaceOut | None = None
    # Whether its database takes names differing only in case for one table (SQL Server): the
    # wizard compares places that way.
    names_ignore_case: bool = False
    # A destination with an engine to run SQL: a job's SQL step can name a connection of it (#431).
    runs_sql: bool = False
    # Its streams are folders the wizard asks for a level at a time (/stream-folders), never whole.
    browsable_streams: bool = False
    cdc_prerequisites: list[str] | None = None
    # A source whose change read never carries a delete (Cosmos DB): reading its changes, a
    # pipeline takes only the delete strategy IGNORE.
    change_read_deletes: bool = True
    # A source whose INCREMENTAL read can stop at a pipeline's max_rows_per_run, whatever its read
    # settings (row_cap_problem): the wizard offers Rows per run only then.
    row_cap: bool = True
    supported_write_modes: list[str] | None = None
    supported_delete_strategies: list[str] | None = None
    target_schema: dict | None = None
    # JSON Schema of the settings a pipeline gives a source on how to read (read_config.options).
    read_schema: dict | None = None
    max_name_bytes: int | None = None
    # The same in characters (UTF-16 units), for a destination that counts them: SQL Server.
    max_name_chars: int | None = None
    # The clouds whose credentials it can sign in with, in place of a password.
    cloud_sign_in: list[str] | None = None
    # The settings a cloud sign-in takes the place of (password; Azure SQL's user too).
    cloud_replaces: list[str] | None = None
    # Per cloud, what the database and the connection need for its sign-in.
    cloud_needs: dict[str, str] | None = None


class AccessCheckOut(BaseModel):
    # One thing a connection was checked for, as one of its roles (#288).
    role: str
    # "Connects", or what its credentials were asked about, in words.
    check: str
    # passed | failed | not_checked (the database can't be asked without changing it) | warning
    # (a right only some pipelines need is missing: never stops a save).
    outcome: str
    detail: str | None = None
    # A statement that grants what a failed check lacks, where there is one.
    fix: str | None = None


class ConnectionCheckOut(BaseModel):
    # False when any check failed. One that was not checked does not fail it.
    ok: bool
    checks: list[AccessCheckOut]


class ConnectionTestOut(ConnectionCheckOut):
    # The first thing that failed, in a line: what Test always answered.
    error: str | None
    checks: list[AccessCheckOut] = []


class TakenStreamOut(BaseModel):
    id: str
    name: str


class StreamsOut(BaseModel):
    streams: list[str]
    pipelines: dict[str, TakenStreamOut] = {}


class StreamFoldersOut(BaseModel):
    # One level of a source whose streams are folders (connectors.base.StreamLevel), and the
    # streams that already have a pipeline, as StreamsOut gives them.
    folders: list[str]
    table: bool = False
    whole: str | None = None
    cut: bool = False
    pipelines: dict[str, TakenStreamOut] = {}


class NamespacesOut(BaseModel):
    namespaces: list[str]


class NamespaceCreate(BaseModel):
    name: Namespace


class WrittenTargetOut(BaseModel):
    namespace: str | None
    table: str
    pipeline: TakenStreamOut


class TargetsOut(BaseModel):
    targets: list[WrittenTargetOut]


class DestinationColumnOut(BaseModel):
    name: str
    type: str
    nullable: bool


class DestinationTableInfoOut(BaseModel):
    namespace: str
    name: str
    columns: list[DestinationColumnOut]
    key: list[str]
    # False until the pipeline's first run makes the table: no columns, key or figures yet.
    exists: bool
    rows: int | None
    bytes: int | None
    pipeline: TakenStreamOut


class UniqueKeyOut(BaseModel):
    columns: list[str]
    primary: bool


class StreamSchemaOut(BaseModel):
    stream: str
    columns: dict[str, str]
    not_null: list[str]
    primary_key: list[str] = []
    # The keys the source vouches for (validation.declared_keys), the primary key first: a
    # pipeline key that includes one of them whole needs nobody's acceptance (#580). Empty for a
    # table with none and for a view; null for a source that declares no keys (a folder of files),
    # where a key is the user's choice and nothing is checked.
    unique_keys: list[UniqueKeyOut] | None = None
    # A view (or anything else that isn't a table) of a source that declares keys: no key of it
    # can be proved (#581).
    view: bool = False
    cursor_columns: list[str] | None = None
    read_options: dict | None = None
    # The columns came from a sample of the stream: the first run may find more.
    sampled: bool = False
    # False when the stream can't be read by CDC though its source can: a folder of files that
    # isn't a Delta table (#108).
    cdc: bool = True


class ValidationOut(BaseModel):
    valid: bool
    errors: list[str]
    # The copied columns the destination would hold less of (#264), once the source was read.
    data_loss: list[DataLoss] = []


class AuditEventOut(BaseModel):
    id: uuid.UUID
    actor_kind: str
    actor_name: str
    action: str
    target_type: str
    target_id: str | None
    target_name: str | None
    detail: dict | None
    created_at: datetime
    # Whether the page the event's target opens is still there: its own for the kinds that have one
    # (a pipeline, a connection, a role, a team, a job, a job run), its pipeline's for a run; None
    # for the rest.
    target_exists: bool | None = None
    # For a connection that still exists: whether the caller may use it (connection_access).
    # One restricted to other teams is named, never linked. None for every other target.
    target_usable: bool | None = None

    model_config = {"from_attributes": True}


class AuditPage(BaseModel):
    items: list[AuditEventOut]
    total: int


class RoleCreate(BaseModel):
    name: RoleName
    description: RoleDescription | None = None
    permissions: list[str]


class RoleUpdate(BaseModel):
    name: RoleName | None = None
    description: RoleDescription | None = None
    permissions: list[str] | None = None


class RoleOut(BaseModel):
    id: str
    name: str
    description: str | None
    builtin: bool
    permissions: list[str]
    user_count: int


class TeamCreate(BaseModel):
    name: TeamName
    description: RoleDescription | None = None
    member_ids: list[uuid.UUID] = Field(default_factory=list, max_length=1000)


class TeamUpdate(BaseModel):
    name: TeamName | None = None
    description: RoleDescription | None = None
    member_ids: list[uuid.UUID] | None = Field(default=None, max_length=1000)


class TeamMemberOut(BaseModel):
    id: str
    email: str


class TeamOut(BaseModel):
    id: str
    name: str
    description: str | None
    members: list[TeamMemberOut]


class PermissionOut(BaseModel):
    permission: str
    description: str
    implies: list[str]


CloudSecret = Annotated[str, Field(min_length=1, max_length=4096)]
SecretName = Annotated[str, Field(min_length=1, max_length=127)]
SecretNamePattern = Annotated[str, Field(min_length=1, max_length=127)]


class CloudCredentialCreate(_Restrictable):
    name: ShortName
    provider: Literal["azure", "aws"]
    # Azure: directory_id, client_id. AWS: access_key_id, region, optionally role_arn.
    settings: dict
    # The client secret or secret access key; stored encrypted and never sent back.
    secret: CloudSecret
    # Teams whose members, besides an Admin, may give a connection this credential: a new one is
    # admins only until teams are listed; null is everyone who may create connections.
    access_teams: list[str] | None = Field(default_factory=list)


class CloudCredentialUpdate(_Restrictable):
    name: ShortName | None = None
    settings: dict | None = None
    # Omitted keeps the stored secret; a changed client or access key id needs it again.
    secret: CloudSecret | None = None
    # Omitted keeps the stored list; an explicit null opens it to everyone.
    access_teams: list[str] | None = None


class CloudCredentialOut(BaseModel):
    id: uuid.UUID
    name: str
    provider: str
    settings: dict
    access_teams: list[str] | None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class CloudCredentialTestOut(BaseModel):
    ok: bool
    # Who the cloud says signed in: the app and directory, or the AWS ARN.
    identity: str | None
    error: str | None


class SecretStoreCreate(_Restrictable):
    name: ShortName
    type: Literal["azure_key_vault"]
    # Azure Key Vault: vault, and with the host's identity optionally client_id.
    settings: dict
    # The host's own identity (a managed or workload identity), or a cloud credential.
    sign_in: Literal["host", "credential"]
    cloud_credential_id: uuid.UUID | None = None
    # The secrets it gives out: names, or prefixes ending in *. A new one gives out none.
    allowed_names: list[SecretNamePattern] = Field(default_factory=list, max_length=100)
    # Teams whose members, besides an Admin, may name its secrets on a connection: a new one is
    # admins only until teams are listed; null is everyone who may edit connections.
    access_teams: list[str] | None = Field(default_factory=list)


class SecretStoreUpdate(_Restrictable):
    name: ShortName | None = None
    settings: dict | None = None
    sign_in: Literal["host", "credential"] | None = None
    # Read only with sign_in: the credential a store signing in with one uses.
    cloud_credential_id: uuid.UUID | None = None
    allowed_names: list[SecretNamePattern] | None = Field(default=None, max_length=100)
    # Omitted keeps the stored list; an explicit null opens it to everyone.
    access_teams: list[str] | None = None


class SecretStoreOut(BaseModel):
    id: uuid.UUID
    name: str
    type: str
    settings: dict
    sign_in: str
    cloud_credential: ConnectionCredentialOut | None
    allowed_names: list[str]
    access_teams: list[str] | None
    # The connections with a secret read from it, by name.
    connections: list[str]
    created_at: datetime
    updated_at: datetime


class SecretStoreTest(BaseModel):
    # A secret to read as proof, by a name the store gives out; without one only the sign-in is
    # tried. Its value is never returned.
    secret_name: SecretName | None = None


class SecretStoreTestOut(BaseModel):
    ok: bool
    # What was proved: the sign-in alone, or that the named secret was read.
    read: str | None
    error: str | None


class ConnectionSecretStoreOut(BaseModel):
    # A secret store as a connection's form shows it: which one and the names it gives out.
    id: str
    name: str
    type: str
    allowed_names: list[str]


WebhookUrl = Annotated[str, Field(min_length=1, max_length=2048)]


class AlertChannelCreate(BaseModel):
    name: ShortName
    url: WebhookUrl
    format: Literal["slack", "json"] = "slack"
    enabled: bool = True


class AlertChannelUpdate(BaseModel):
    name: ShortName | None = None
    # Omitted keeps the stored URL, which is never sent back.
    url: WebhookUrl | None = None
    format: Literal["slack", "json"] | None = None
    enabled: bool | None = None


class AlertChannelOut(BaseModel):
    id: uuid.UUID
    name: str
    url_host: str
    format: str
    enabled: bool
    created_at: datetime

    model_config = {"from_attributes": True}


class AlertTestOut(BaseModel):
    ok: bool
    error: str | None


class AlertDeliveryOut(BaseModel):
    id: uuid.UUID
    channel_id: uuid.UUID | None
    channel_name: str
    pipeline_id: uuid.UUID | None
    pipeline_name: str | None
    # Whether the pipeline is still there: a delivery outlives it, and its page would not load.
    pipeline_exists: bool
    event: str
    text: str
    status: str
    attempts: int
    last_error: str | None
    created_at: datetime
    sent_at: datetime | None


class AlertDeliveryPage(BaseModel):
    items: list[AlertDeliveryOut]
    total: int


# Every key expires: a forgotten one stops working by itself.
ExpiresInDays = Annotated[int, Field(strict=True, ge=1, le=365)]
# A key's allowed addresses: enough for a CI provider's published ranges, bounded for the check.
MAX_ALLOWED_IPS = 100


class ApiKeyCreate(BaseModel):
    name: ShortName
    permissions: list[str]
    expires_in_days: ExpiresInDays = 90
    # The restricted connections the key may use; unrestricted ones need no listing.
    connection_ids: list[uuid.UUID] = []
    # Addresses and ranges ("203.0.113.0/24") the key may be used from; empty means any.
    allowed_ips: Annotated[list[str], Field(max_length=MAX_ALLOWED_IPS)] = []


class ApiKeyRotate(BaseModel):
    expires_in_days: ExpiresInDays = 90


class ApiKeyUpdate(BaseModel):
    # Only where the key may be used from changes after it is made; its permissions never do.
    allowed_ips: Annotated[list[str], Field(max_length=MAX_ALLOWED_IPS)]


class ApiKeyOut(BaseModel):
    id: uuid.UUID
    name: str
    prefix: str
    permissions: list[str]
    connection_ids: list[uuid.UUID]
    allowed_ips: list[str]
    created_by: str
    created_by_id: uuid.UUID | None
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None
    expired: bool


class ApiKeyCreated(ApiKeyOut):
    # The only time the key itself is returned; only its hash is stored.
    token: str


# The SQL of a job's step (#431): sent to the destination as it is, never trimmed.
SqlText = Annotated[str, Field(min_length=1, max_length=100_000), AfterValidator(_not_blank), AfterValidator(_no_nul)]

MAX_JOB_STEPS = 50


class JobStepIn(BaseModel):
    kind: Literal["PIPELINE", "SQL"]
    pipeline_id: uuid.UUID | None = None
    name: Name | None = None
    connection_id: uuid.UUID | None = None
    statement: SqlText | None = None
    # A SQL step's alone: 0, the default, never retries it. A pipeline step's retries are its pipeline's.
    max_retries: MaxRetries = 0
    retry_delay_seconds: RetryDelay = DEFAULT_RETRY_DELAY_SECONDS
    # Starts together with the step before it, not after it. Never on a job's first step.
    with_previous: bool = False

    @model_validator(mode="after")
    def _one_kind(self):
        sql = {"name": self.name, "connection_id": self.connection_id, "statement": self.statement}
        if self.kind == "PIPELINE":
            given = sorted(key for key, value in sql.items() if value is not None)
            if self.pipeline_id is None:
                raise ValueError("a PIPELINE step needs pipeline_id")
            if given or self.max_retries:
                raise ValueError("a PIPELINE step takes only pipeline_id: its retries are its pipeline's")
        else:
            missing = sorted(key for key, value in sql.items() if value is None)
            if missing:
                raise ValueError(f"a SQL step needs {', '.join(missing)}")
            if self.pipeline_id is not None:
                raise ValueError("a SQL step takes no pipeline_id")
        return self


JobSteps = Annotated[list[JobStepIn], Field(min_length=1, max_length=MAX_JOB_STEPS)]

# A job's parameters (#582). A value is sent as JSON's own or as its text, and kept as its one
# text (parameters.canonical).
ParameterName = Annotated[str, Field(pattern=NAME_PATTERN)]
ParameterValue = StrictBool | StrictInt | StrictFloat | Annotated[StrictStr, Field(max_length=1000)] | None


class JobParameterIn(BaseModel):
    name: ParameterName
    type: ParameterType
    # What a run has when it is given no other value; null is SQL's NULL.
    default: ParameterValue = None

    @model_validator(mode="after")
    def _of_its_type(self):
        try:
            self.default = canonical(self.type, self.default)
        except ValueError as exc:
            raise ValueError(f"the default of {self.name} {exc}") from None
        return self


def _distinct_names(given: list[JobParameterIn]) -> list[JobParameterIn]:
    names = [p.name for p in given]
    if len(set(names)) != len(names):
        raise ValueError("two parameters have one name")
    return given


JobParameters = Annotated[list[JobParameterIn], Field(max_length=MAX_PARAMETERS), AfterValidator(_distinct_names)]


class JobCreate(BaseModel):
    name: Name
    description: Description | None = None
    schedule_type: str = "MANUAL"
    schedule_config: dict | None = None
    steps: JobSteps
    parameters: JobParameters = []


class JobUpdate(BaseModel):
    # Every field optional, as PipelineUpdate. `steps` and `parameters`, when sent, are each the
    # whole new list.
    name: Name | None = None
    description: Description | None = None
    schedule_type: str | None = None
    schedule_config: dict | None = None
    steps: JobSteps | None = None
    parameters: JobParameters | None = None

    @model_validator(mode="after")
    def _no_null_for_required_fields(self):
        nulled = sorted(
            f
            for f in self.model_fields_set & {"name", "schedule_type", "steps", "parameters"}
            if getattr(self, f) is None
        )
        if nulled:
            raise ValueError(f"cannot be null: {', '.join(nulled)}")
        return self


class JobStepOut(BaseModel):
    kind: str
    # Whether it runs beside the step before it: the steps so joined are one group.
    with_previous: bool = False
    # A PIPELINE step. Its pipeline's status, so a page can say a paused one will fail the job.
    pipeline_id: str | None = None
    pipeline_name: str | None = None
    pipeline_status: str | None = None
    # Where its pipeline reads and writes, and the connection at each end; null for a pipeline
    # since deleted.
    reads_from: PlaceOut | None = None
    writes_to: PlaceOut | None = None
    source_connection_name: str | None = None
    destination_connection_name: str | None = None
    # A SQL step.
    name: str | None = None
    connection_id: str | None = None
    connection_name: str | None = None
    statement: str | None = None
    max_retries: int | None = None
    retry_delay_seconds: int | None = None


class JobParameterOut(BaseModel):
    name: str
    type: str
    default: str | None = None


class JobParameterValueOut(BaseModel):
    # A parameter at the value a run, or one attempt at a SQL step, had: `name` is the job's own
    # name for a run's, and the parameter as the step's text spells it for an attempt's
    # (params.day, steps["Load orders"].rows_written). `value` is its text; null is NULL.
    name: str
    type: str
    value: str | None = None


class JobLastRunOut(BaseModel):
    id: str
    status: str
    queued_at: str | None
    completed_at: str | None
    error_message: str | None = None
    # Since when it has waited on something only a person can end; null when it waits on nothing.
    waiting_since: str | None = None


class JobRecentRunOut(BaseModel):
    id: str
    status: str
    queued_at: str | None
    completed_at: str | None


class JobOut(BaseModel):
    id: str
    name: str
    description: str | None
    schedule_type: str
    schedule_config: dict | None
    status: str
    steps: list[JobStepOut]
    # The parameters its SQL steps may name as {{ params.name }}, each with its default.
    parameters: list[JobParameterOut] = []
    last_run: JobLastRunOut | None = None
    # When its schedule next queues a run; null for a manual, paused or held job, and while one is
    # going.
    next_run_at: str | None = None
    # The connection that holds it, when one its steps act through is paused or disabled: no run
    # of it starts, though its own status says nothing of that. Null when none is.
    held_by: HeldByOut | None = None
    # Since when its runs have been failing: the first failed run with no success after it.
    failing_since: str | None = None
    # Its latest runs, newest first, on GET /jobs/{id} alone; null in the list.
    recent_runs: list[JobRecentRunOut] | None = None
    # Whether the caller may change or run it: the use of every connection its steps act through.
    usable: bool = True
    created_at: str | None = None
    updated_at: str | None = None


class JobStepAttemptOut(BaseModel):
    # One attempt at a step: a run of its pipeline (`run_id`, on the Runs page) or of its SQL.
    run_id: str | None = None
    attempt: int
    status: str
    scheduled_for: str | None = None
    queued_at: str | None = None
    started_at: str | None = None
    completed_at: str | None = None
    error_message: str | None = None
    # A SQL step's error is the database's own words, shown only to someone who may use the
    # step's connection: true when there is one and the caller may not see it.
    error_hidden: bool = False
    # A SQL step's, as its database counted them; a pipeline step's are rows_read and rows_written.
    rows_affected: int | None = None
    rows_read: int | None = None
    rows_written: int | None = None
    # A SQL step's: the value of each parameter its text names, as this attempt sent it; null when
    # it names none, or ended before it had them.
    parameters: list[JobParameterValueOut] | None = None


class JobRunStepOut(JobStepOut):
    # PENDING until the job run reaches it, then its latest attempt's status; NOT_RUN when the
    # job run ended before it; SKIPPED when the run began after it, or retries a run it had
    # succeeded in.
    status: str
    # Why a step of a run still going has not started, when only a person ends the wait: its
    # pipeline is paused, or a connection it acts through is paused or disabled.
    waiting_on: str | None = None
    attempts: list[JobStepAttemptOut] = []


class JobRunOut(BaseModel):
    id: str
    job_id: str
    job_name: str
    status: str
    # The number of the step it is on, from 1, the first of them when it is on several that run
    # side by side (those after it marked with_previous); null once it has ended.
    current_step: int | None
    # The number of the step it began at, from 1: past 1 for a run a person started from a step,
    # or a retry (`retry_of`, the job run it retries). The steps it left out are SKIPPED.
    start_step: int = 1
    retry_of: str | None = None
    # Whether it can be retried from the step it stopped at (POST /job-runs/{id}/retry): it
    # failed or was canceled, is its job's latest run, and the job's steps are still the same
    # steps in the same order.
    can_retry: bool = False
    # The number of the step a retry would begin at, from 1; null when it can't be retried.
    retry_step: int | None = None
    scheduled_for: str | None
    queued_at: str | None
    completed_at: str | None
    error_message: str | None
    # Whether the caller may use every connection the run acts through, by the steps it was
    # queued with: canceling it needs that.
    usable: bool = True
    # Since when it has waited on something only a person can end (a step's waiting_on says
    # what); null when it waits on nothing.
    waiting_since: str | None = None
    # The job's parameters at the values this run was queued with.
    parameters: list[JobParameterValueOut] = []
    steps: list[JobRunStepOut]


class JobRunStart(BaseModel):
    # The step to begin at, from 1; the first step when left out.
    from_step: int | None = Field(default=None, ge=1, le=MAX_JOB_STEPS)
    # Values for the job's parameters, by name, in place of their defaults for this run alone.
    parameters: dict[ParameterName, ParameterValue] | None = Field(default=None, max_length=MAX_PARAMETERS)


class JobRunPage(BaseModel):
    items: list[JobRunOut]
    total: int
