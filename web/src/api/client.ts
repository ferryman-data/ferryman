import type { AccountBackground } from '../background'
import type { AccountTheme } from '../theme'

// A user as the Users page lists them (UserOut).
export interface UserRow {
  id: string
  email: string
  tenant_id: string
  role: string
  // The role's display name: ADMIN and MEMBER, or a custom role's name.
  role_name: string
}

// The signed-in user, from /me and login (MeOut).
export interface User extends UserRow {
  // The tenant the user works in.
  tenant_name: string
  // What the user may do (engine/src/ferryman/permissions.py). Hides what they can't use; the
  // API refuses it regardless.
  permissions: string[]
  theme: AccountTheme | null
  // The background the account chose (background.ts), null when it has chosen none.
  background: AccountBackground | null
  // The version the deployment runs, shown in the sidebar.
  version: string
}

// What the sign-in page offers (SignInMethods).
export interface SignInMethods {
  // 'limited': a password works only for the accounts kept for when the provider is down.
  password: 'all' | 'limited'
  // The provider's name for the button, or null when single sign-on isn't set up.
  sso: string | null
}

export interface Role {
  id: string
  name: string
  description: string | null
  builtin: boolean
  permissions: string[]
  user_count: number
}

export interface Team {
  id: string
  name: string
  description: string | null
  members: { id: string; email: string }[]
}

export interface PermissionInfo {
  permission: string
  description: string
  implies: string[]
}

export interface AuditEvent {
  id: string
  // A user (actor_name is the email) or an API key (actor_name is the key's name).
  actor_kind: 'user' | 'api_key'
  actor_name: string
  action: string
  target_type: string
  target_id: string | null
  target_name: string | null
  detail: Record<string, unknown> | null
  created_at: string
  // Whether the page the target opens is still there: its own for the kinds that have one (a
  // pipeline, a connection, a role, a team, a job, a job run), its pipeline's for a run; null or
  // absent for the rest. Link only on true.
  target_exists?: boolean | null
  // For a connection that still exists: whether the viewer may use it. One restricted to other
  // roles is named, never linked. Null or absent for every other target.
  target_usable?: boolean | null
}

export interface AuditPage {
  items: AuditEvent[]
  total: number
}

export interface JsonSchemaProp {
  type?: string
  title?: string
  'x-secret'?: boolean
  // Presentation hints from the connector's schema: file under Credentials, and share a row
  // with the field before.
  'x-group'?: 'credentials'
  'x-pair'?: boolean
  // How much of its row a field takes: a port beside a host only what it holds, a secret pasted
  // whole the row to itself. And a secret of many lines (a PEM key).
  'x-width'?: 'short' | 'full'
  'x-multiline'?: boolean
  // Where a destination's target setting is prefilled from: the source's namespace or stream.
  'x-default-from'?: 'source.namespace' | 'source.stream'
  description?: string
  enum?: string[]
  default?: string | boolean | number
  // A whole number's bounds (type 'integer').
  minimum?: number
  maximum?: number
  examples?: (string | number)[]
  minLength?: number
  maxLength?: number
  // A name a destination takes, and what to say when one doesn't match.
  pattern?: string
  'x-pattern-hint'?: string
  // A source's read settings: each choice's name on the form, and the value (or any of the
  // values) of other settings this one is shown for.
  'x-enum-titles'?: Record<string, string>
  'x-when'?: Record<string, string | string[]>
  // A read setting an existing pipeline may change, since it doesn't decide the columns.
  'x-editable'?: boolean
  // A destination's target setting that says how source names become its own: the value
  // `upper_snake` writes them in upper snake case (lib/names.ts), any other as in the source.
  'x-names'?: boolean
}

// A table inside its namespace, as the server says to show it: sales.orders, lake/sales/orders.
export interface Place {
  namespace: string | null
  table: string
  separator?: string
}

// What a source says a pipeline may set about how it reads its stream (a folder's file format),
// stored as read_config.options.
export interface ReadSchema {
  properties?: Record<string, JsonSchemaProp>
}

// A number's field holds what was typed (a string) until that is a whole number in its bounds.
export type ReadOptions = Record<string, string | boolean | number>

// What a destination says a pipeline may set about where it writes.
export interface TargetSchema {
  properties?: Record<string, JsonSchemaProp>
}

interface JsonSchema {
  type?: string
  properties?: Record<string, JsonSchemaProp>
  required?: string[]
}

export interface ConnectorCatalogEntry {
  // The stable key a connection stores ("postgres"); display_name is the product name people
  // pick it by ("PostgreSQL"), the key when a connector declares none.
  name: string
  display_name: string
  // 'both': the settings of a connection that is both, for a connector that is both; it carries
  // only the connection's settings and sign-in, never a role's capabilities.
  role: ConnectionRole | 'both'
  config_schema: JsonSchema
  // Sources offering CDC: what the source database must provide.
  cdc_prerequisites?: string[]
  // False for a source whose change read never carries a delete (Cosmos DB's change feed).
  change_read_deletes?: boolean
  // False for a source whose INCREMENTAL read can't stop at a number of rows (Cosmos DB): Rows per
  // run is not offered for it.
  row_cap?: boolean
  supported_strategies?: string[]
  // Sources with a level above their streams (a schema, a database) that a connection may
  // leave unset: the config key it lives under, the connector's word for it, its default.
  // separator: what joins a namespace to a table when one is shown ('.', or '/' for a container).
  namespace?: { key: string; label: string; default: string | null; creatable?: boolean; separator?: string }
  // Whether its database takes names differing only in case for one namespace or table (SQL
  // Server): places on it are compared that way, as the server compares them.
  names_ignore_case?: boolean
  // Its streams are folders, asked for a level at a time (listStreamFolders), never whole.
  browsable_streams?: boolean
  // Destinations: what a pipeline can set about where it writes (namespace, table).
  target_schema?: TargetSchema
  read_schema?: ReadSchema | null
  // The longest a destination's schema or table name may be, in UTF-8 bytes; absent for none.
  max_name_bytes?: number | null
  // The same in characters (UTF-16 units, as JavaScript counts them), for SQL Server.
  max_name_chars?: number | null
  supported_write_modes?: string[]
  supported_delete_strategies?: string[]
  // The clouds whose credentials it can sign in with instead of a password.
  cloud_sign_in?: CloudProvider[]
  // What a cloud sign-in takes the place of (password; Azure SQL's user too), and per cloud what
  // the database and the connection need for it.
  cloud_replaces?: string[]
  cloud_needs?: Partial<Record<CloudProvider, string>>
  // Destinations: whether a job's SQL step can run on a connection of it.
  runs_sql?: boolean
}

export type ConnectionRole = 'source' | 'destination'

// One table a pipeline writes, as the Catalog describes it (#214, #449): read from the
// destination, metadata only. `exists` is false until the pipeline's first run makes it, with no
// columns, key or figures; `rows` and `bytes` are the database's own estimates.
export interface DestinationTableInfo {
  namespace: string
  name: string
  exists: boolean
  columns: { name: string; type: string; nullable: boolean }[]
  key: string[]
  rows: number | null
  bytes: number | null
  pipeline: { id: string; name: string }
}

export interface Connection {
  id: string
  name: string
  // What pipelines may do with it: read from it, write to it, or both, in that order.
  roles: ConnectionRole[]
  connector: string
  config: Record<string, unknown>
  // Equal for connections that reach one database; compare it, never read it.
  database_key: string
  // Where it points, in its connector's own settings: the first database setting (host, server,
  // account) and the namespace it sets; null when unset. Display them, never read config for them.
  server?: string | null
  namespace?: string | null
  // The roles, besides Admin, that may use it; null is everyone who can use connections.
  access_teams: string[] | null
  // The most runs that read or write through it at one time; null or absent when it has no limit.
  max_concurrent_runs?: number | null
  // Its own state (#484): not ACTIVE, nothing runs through it; DISABLED, no pipeline is made on it.
  status?: 'ACTIVE' | 'PAUSED' | 'DISABLED'
  // The cloud credential it signs in with instead of a password; null when it uses a password.
  cloud_credential: ConnectionCredential | null
  // The secret settings read from a secret store; absent or empty when none is.
  store_secrets?: ConnectionStoreSecret[]
  // Whether the signed-in user (or key) may use it: test it, list its tables, build on it.
  usable: boolean
  // The pipelines that read or write through it. null or absent when the server did not look
  // them up (the viewer lacks pipelines:view): never read that as "none use it".
  pipelines?: { id: string; name: string }[] | null
}

// An edit that moves where pipelines read or write restarts them from the beginning; what the
// server couldn't clean up after them (a replication slot on the old server) is in warnings.
export interface ConnectionChange {
  name: string
  // Omitted keeps them; a role pipelines use can't be taken away (409).
  roles?: ConnectionRole[]
  config: Record<string, unknown>
  access_teams: string[] | null
  // Omitted keeps the stored limit; null lifts it.
  max_concurrent_runs?: number | null
  cloud_credential_id?: string | null
  // The pipelines the user confirmed this change restarts: the save is refused if it would
  // restart any others.
  confirmed_restarts?: string[]
}

export interface RestartedPipeline {
  id: string
  name: string
  ends: ConnectionRole[] // which of its ends the change moves
  drops_slot: boolean // a CDC source: its replication slot on the old server is dropped
  deletes_missing: boolean // CDC with HARD_DELETE: the destination loses rows the new source lacks
}

export interface ConnectionUpdated extends Connection {
  restarted: RestartedPipeline[]
  warnings: string[]
}

// A cloud credential as a connection names it.
export interface ConnectionCredential {
  id: string
  name: string
  provider: CloudProvider
}

export interface AccessTeam {
  key: string
  name: string
}

// One thing a connection was checked for, as one of its roles (#288): that it connects, or what
// its credentials were asked about. `fix` is a statement that grants what a failed one lacks.
export interface AccessCheck {
  role: ConnectionRole
  check: string
  outcome: 'passed' | 'failed' | 'not_checked' | 'warning'
  detail: string | null
  fix: string | null
}

// False when any check failed. One that could not be checked does not fail it.
export interface ConnectionCheckResult {
  ok: boolean
  checks: AccessCheck[]
}

export interface TestResult extends ConnectionCheckResult {
  // The first thing that failed, in a line.
  error: string | null
}

export interface EnumOption {
  value: string
  description: string
}

export interface MatrixConstraints {
  read_strategy_forces_write_mode: Record<string, string>
  write_mode_requires_read_strategy: Record<string, string[]>
  delete_strategy_requires_read_strategy: Record<string, string[]>
  delete_strategy_requires_write_mode: Record<string, string[]>
  primary_key_required: boolean
}

export interface CatalogOptions {
  read_strategies: EnumOption[]
  write_modes: EnumOption[]
  delete_strategies: EnumOption[]
  // What a run does when a source column's type changes incompatibly: STOP or REBUILD.
  type_change_policies: EnumOption[]
  schedule_types: EnumOption[]
  run_statuses: EnumOption[]
  constraints: MatrixConstraints
  // FERRYMAN_RUN_TIMEOUT_SECONDS: the limit of a pipeline that sets none.
  run_timeout_default_seconds: number
}

export interface UniqueKey {
  columns: string[]
  primary: boolean
}

// A key somebody accepted though the source can't prove it unique (#580).
export interface AcceptedKey {
  kind: 'NO_SOURCE_KEY' | 'REPLACES_SOURCE_KEY'
  columns: string[]
  by: string
  at: string
}

export interface StreamSchema {
  stream: string
  columns: Record<string, string>
  not_null: string[]
  // The source's own PRIMARY KEY, in key order; empty when it has none.
  primary_key: string[]
  // The keys the source vouches for, the primary key first (#580): a pipeline key holding one of
  // them whole needs nobody's acceptance. Empty for a table with none and for a view; absent or
  // null for a source that declares no keys (a folder of files), where nothing is checked.
  unique_keys?: UniqueKey[] | null
  // A view of a source that declares keys: no key of it can be checked (#581).
  view?: boolean
  // The only columns an INCREMENTAL read can follow; absent or null: any column.
  cursor_columns?: string[] | null
  // The read settings the columns were read with, defaults and what the source worked out
  // filled in; absent or null for a source that takes none.
  read_options?: ReadOptions | null
  // The columns came from a sample of the stream (setting a pipeline up): a run may find more.
  sampled: boolean
  // false when the table can't be read by CDC though its source can: a folder of files that
  // isn't a Delta table, which has no change feed.
  cdc: boolean
}

export interface RunPage {
  items: Run[]
  total: number
}

export interface NextRun {
  at: string
  attempt: number
  // continue: the next part of a capped read, queued as soon as the last part succeeded.
  kind: 'scheduled' | 'retry' | 'continue'
}

// A capped read under way: the rows its runs have read so far, and when its first run was queued.
export interface Backfill {
  rows: number
  since: string | null
}

// A column the destination holds less of than the source has (#264): a time's fractional digits
// cut (SQL Server's seventh, in Postgres or Delta), or a numeric with no declared scale rounded.
// `key`: the column is in the pipeline's key, where two source rows differing only in what is
// lost become one row. The server's answer, sent back as it came in an acknowledgement.
export interface DataLoss {
  column: string
  kind: 'FRACTION_CUT' | 'NUMERIC_ROUNDED'
  from: string
  to: string
  key: boolean
}

// One that someone accepted: who (an email or a key's name) and when.
export interface DataLossAcknowledged extends DataLoss {
  by: string
  at: string
}

export interface Pipeline {
  id: string
  name: string
  description: string | null
  // Where its schema history starts.
  created_at?: string | null
  source_connection_id: string
  destination_connection_id: string
  // Whether the caller may change or run it: false when a connection of it is restricted to
  // teams they are not in. They still see it.
  usable?: boolean
  // The connections' connector keys ("postgres"), for the product icons.
  source_connector?: string | null
  destination_connector?: string | null
  // The connections' names: a page names the route without listing connections (#138).
  source_connection_name?: string | null
  destination_connection_name?: string | null
  stream: string
  read_strategy: string
  write_mode: string
  delete_strategy: string
  primary_key_columns: string[]
  // Set while the key is one somebody accepted unproved; null or absent otherwise.
  unverified_key?: AcceptedKey | null
  read_config: Record<string, unknown> | null
  target_config?: Record<string, string> | null
  schedule_type: string
  schedule_config: Record<string, unknown> | null
  // null: the deployment's default limit.
  run_timeout_seconds?: number | null
  // The most rows one run of an INCREMENTAL pipeline reads; null: no cap.
  max_rows_per_run?: number | null
  // How often a failed run is retried, and the wait before the first retry, doubled each time.
  max_retries: number
  retry_delay_seconds: number
  // Set while a capped read hasn't reached the end yet; null otherwise.
  backfill?: Backfill | null
  // STOP or REBUILD.
  type_change: string
  // The lineage columns it writes (#451): `run_id`, `first_seen_at`.
  lineage_columns: string[]
  // The destination's columns the source no longer has, as the latest run found them.
  columns_not_in_source: string[]
  // Ferryman's own columns its table keeps and it no longer writes, as the latest run found them.
  columns_not_written: string[]
  // What the destination holds less of: accepted, and found by the latest run with nobody's
  // acceptance.
  data_loss_acknowledged: DataLossAcknowledged[]
  data_loss_unacknowledged: DataLoss[]
  status: string
  last_run?: { id: string; status: string; queued_at: string | null; completed_at: string | null } | null
  next_run?: NextRun | null
  held_by?: HeldBy | null
  // Where the pipeline writes, as the server works it out (the connection's namespace and the
  // stream's name unless the pipeline says otherwise).
  writes_to?: Place | null
  // Where it reads, the same way: the pipeline's namespace, else the connection's, else the
  // connector's default.
  reads_from?: Place | null
  // Set from "Restart from…": where the next run starts instead of the last checkpoint, until a
  // run succeeds.
  restart?: Restart | null
  // The job it is a step of, which then starts it in its order; null when it is in none.
  job?: JobRef | null
}

export interface JobRef {
  id: string
  name: string
}

// A step of a job: a pipeline, or SQL run on a destination connection.
export interface JobStep {
  kind: 'PIPELINE' | 'SQL'
  // Starts together with the step before it, not after it: steps so joined run side by side.
  with_previous?: boolean
  pipeline_id?: string | null
  pipeline_name?: string | null
  pipeline_status?: string | null
  // Where its pipeline reads and writes, and the connection at each end; absent once the
  // pipeline is deleted.
  reads_from?: Place | null
  writes_to?: Place | null
  source_connection_name?: string | null
  destination_connection_name?: string | null
  name?: string | null
  connection_id?: string | null
  connection_name?: string | null
  statement?: string | null
  // A SQL step's alone: 0 never runs it twice.
  max_retries?: number | null
  retry_delay_seconds?: number | null
}

// A value a job's SQL steps name as {{ params.name }}: its type and what a run has when it is
// given no other. `default` is the value's text; null is SQL's NULL.
export interface JobParameter {
  name: string
  type: string
  default: string | null
}

// A parameter at the value a run, or one attempt at a SQL step, had. An attempt's `name` is the
// parameter as the step's text spells it (params.day, steps["Load orders"].rows_written).
export interface JobParameterValue {
  name: string
  type: string
  value: string | null
}

export interface Job {
  id: string
  name: string
  description: string | null
  schedule_type: string
  schedule_config: Record<string, unknown> | null
  status: string
  // The connection that holds it, when one its steps act through is paused or disabled: no run
  // of it starts. Its own status is untouched.
  held_by?: HeldBy | null
  steps: JobStep[]
  parameters?: JobParameter[]
  last_run?: {
    id: string
    status: string
    queued_at: string | null
    completed_at: string | null
    error_message?: string | null
    // Since when it has waited on something only a person can end; null when it waits on nothing.
    waiting_since?: string | null
  } | null
  // When its schedule next queues a run; null for a manual or paused job, and while one is going.
  next_run_at?: string | null
  // Since when its runs have been failing: the first failed run with no success after it.
  failing_since?: string | null
  // Its latest runs, newest first, with the job's own page alone; null in the list.
  recent_runs?: JobRecentRun[] | null
  // Whether the caller may change or run it: the use of every connection its steps act through.
  usable?: boolean
}

export interface JobRecentRun {
  id: string
  status: string
  queued_at: string | null
  completed_at: string | null
}

// What a step is sent as: a pipeline's id, or a SQL step's name, connection, text and retries.
export interface JobStepBody {
  kind: 'PIPELINE' | 'SQL'
  with_previous?: boolean
  pipeline_id?: string
  name?: string
  connection_id?: string
  statement?: string
  max_retries?: number
  retry_delay_seconds?: number
}

export interface JobBody {
  name: string
  description: string | null
  schedule_type: string
  schedule_config: Record<string, unknown> | null
  steps: JobStepBody[]
  // The whole list when sent; left out, a job's stay as they are.
  parameters?: JobParameter[]
}

// One attempt at a step: a run of its pipeline (`run_id`) or of its SQL.
export interface JobStepAttempt {
  run_id: string | null
  attempt: number
  status: string
  scheduled_for: string | null
  queued_at: string | null
  started_at: string | null
  completed_at: string | null
  error_message: string | null
  // A SQL step has an error the caller may not see: it is for whoever may use its connection.
  error_hidden?: boolean
  // A SQL step's, as its database counted them; a pipeline step's are the two after it.
  rows_affected: number | null
  rows_read?: number | null
  rows_written?: number | null
  // A SQL step's: the values this attempt handed its database, null before it ran.
  parameters?: JobParameterValue[] | null
}

export interface JobRunStep extends JobStep {
  // PENDING until the job run reaches it, then its latest attempt's status; NOT_RUN when the
  // job run ended before it; SKIPPED when the run began after it, or retries one it succeeded in.
  status: string
  // Why a step of a run still going has not started, when only a person ends the wait.
  waiting_on?: string | null
  attempts: JobStepAttempt[]
}

export interface JobRun {
  id: string
  job_id: string
  job_name: string
  status: string
  // The number of the step it is on, from 1, the first of them when it is on several that run
  // side by side; null once it has ended.
  current_step: number | null
  // The step it began at, from 1: past 1 for a run started from a step, or a retry (`retry_of`).
  start_step?: number
  retry_of?: string | null
  // Whether the server would retry it from the step it stopped at.
  can_retry?: boolean
  // The step a retry would begin at, from 1; null when it can't be retried.
  retry_step?: number | null
  scheduled_for: string | null
  queued_at: string | null
  completed_at: string | null
  error_message: string | null
  // Whether the caller may use every connection the run acts through, by the steps it was
  // queued with.
  usable?: boolean
  // Since when it has waited on something only a person can end; a step's waiting_on says what.
  waiting_since?: string | null
  // The job's parameters at the values this run was queued with.
  parameters?: JobParameterValue[]
  steps: JobRunStep[]
}

export interface JobRunPage {
  items: JobRun[]
  total: number
}

export interface Restart {
  from: 'start' | 'run'
  // For "run": the run chosen, and its watermark, copied in.
  run_id?: string | null
  cursor_column?: string | null
  cursor_value?: string | number | null
  // The watermark digit for digit, as RestartPoint's.
  cursor_text?: string | null
  completed_at?: string | null
  set_at: string
  // 'connection': set because its connection moved; it can't be canceled, the old checkpoint
  // describing the old place. 'table': set because a delete that did not finish may have dropped its table, the same.
  because?: 'connection' | 'table' | null
}

// A watermark past runs left, once, and the run a restart from it names.
export interface RestartPoint {
  run_id: string
  completed_at: string | null
  cursor_value: string | number
  // The watermark digit for digit: a bigint past 2^53 is already rounded in cursor_value.
  cursor_text: string
  later_runs: number
}

export interface PipelineCreate {
  name: string
  source_connection_id: string
  destination_connection_id: string
  stream: string
  read_strategy: string
  write_mode: string
  delete_strategy: string
  primary_key_columns: string[]
  // The user accepts a key the source can't prove unique (lib/key.ts).
  // null, on an edit: the stored acceptance is withdrawn (the table now declares the key).
  accept_unverified_key?: 'NO_SOURCE_KEY' | 'REPLACES_SOURCE_KEY' | null
  read_config?: Record<string, unknown> | null
  target_config?: Record<string, string> | null
  type_change?: string
  lineage_columns?: string[]
  schedule_type: string
  schedule_config?: Record<string, unknown> | null
  run_timeout_seconds?: number | null
  max_rows_per_run?: number | null
  max_retries?: number
  retry_delay_seconds?: number
  // The data loss pre-flight named that the user accepted.
  acknowledged_data_loss?: DataLoss[]
}

export interface ValidateResult {
  valid: boolean
  errors: string[]
  // The copied columns the destination would hold less of, once the source was read.
  data_loss?: DataLoss[]
}

export interface Run {
  id: string
  pipeline_id: string
  // The server's name for it: runs:view doesn't imply listing pipelines (#138).
  pipeline_name: string
  status: string
  attempt: number
  // null when the run is past the pipeline's current limit: its retries were lowered since.
  max_attempts: number | null
  // FAILED runs only, worked out by the API beside the scheduler's retry rule.
  retry: 'exhausted' | 'retried' | 'pending' | 'superseded' | 'inactive' | 'held' | null
  next_attempt_at: string | null
  // Why a queued run has not started, when a connection is why: it is paused or disabled (#484),
  // or at its limit on runs at once, whose number `limit` then is. The connection is null for a
  // viewer who may not see pipelines; the reason is always given.
  waiting_on?: {
    connection_id: string | null
    connection_name: string | null
    limit: number | null
    reason: 'limit' | 'paused' | 'disabled'
  } | null
  scheduled_for: string | null
  worker_id: string | null
  queued_at: string | null
  // When a worker took the run: where its wait in the queue ends. started_at comes once the run
  // has connected and prepared. null or absent on a run not taken, or taken before it was kept.
  claimed_at?: string | null
  started_at: string | null
  staged_at: string | null
  completed_at: string | null
  // Of the time before staged_at: getting rows from the source, and writing them to staging.
  // Connecting and preparing the destination's table are in neither. null or absent on a run that
  // has not staged or that ran before they were recorded.
  read_seconds?: number | null
  stage_seconds?: number | null
  records_extracted: number
  records_written: number
  records_skipped: number
  // null for runs from before these were recorded, and until a run succeeds.
  records_inserted: number | null
  records_updated: number | null
  records_deleted: number | null
  error_message: string | null
  // The job run it is a step of, and that job while it exists.
  job_run_id?: string | null
  job?: JobRef | null
  checkpoint_data: Record<string, unknown> | null
  // What the run changed in the destination table; null or absent when nothing.
  schema_changes?: SchemaChange[] | null
  // What the source said of the stream's size as the run read it; null or absent when nothing.
  source_stats?: SourceStats | null
}

// A Cosmos DB container's documents, size and partition key ranges, sizes in kilobytes: the
// source's own estimates, any of which can be missing.
export interface SourceStats {
  documents?: number
  documents_kb?: number
  size_kb?: number
  partitions?: PartitionStats[]
  // What the run's own reads were charged, which is the run's and not the container's.
  request_units?: number
}

export interface PartitionStats {
  id: string
  documents?: number
  size_kb?: number
  largest_key_kb?: number
}

export interface SchemaChange {
  column: string
  change:
    | 'added'
    | 'widened'
    | 'converted'
    | 'kept_as'
    | 'no_longer_in_source'
    | 'not_null_set'
    | 'not_null_dropped'
    | 'key_replaced'
  from?: string
  to?: string
  // kept_as: where the column's earlier values are.
  kept_as?: string
}

// What one run changed in its pipeline's destination table, kept after the run itself is
// deleted: run_id is then null.
export interface SchemaChangeEvent {
  id: string
  changed_at: string
  run_id: string | null
  changes: SchemaChange[]
}

export interface SchemaChangePage {
  items: SchemaChangeEvent[]
  total: number
}

// Totals over successful runs: a pipeline's, or the whole tenant's. The change counts start at changes_counted_since:
// older runs count towards records_read only.
export interface RunStats {
  succeeded_runs: number
  records_read: number
  records_inserted: number
  records_updated: number
  records_deleted: number
  // The oldest successful run counted: run retention purges older runs.
  counted_since: string | null
  changes_counted_since: string | null
}

export type FlowWindow = '24h' | '7d' | '30d'

// One pipeline on the Data flow page: where it reads and writes, how it stands, and the rows its
// successful runs read in the window (as the record totals count them).
// The connection holding a pipeline: paused or disabled, so nothing runs for the pipeline though
// its own status says nothing of that (#484).
export interface HeldBy {
  connection_id: string
  connection_name: string
  state: 'PAUSED' | 'DISABLED'
}

export interface FlowPipeline {
  id: string
  name: string
  status: string
  held_by?: HeldBy | null
  // The job it is a step of, which is what runs it.
  job?: JobRef | null
  last_run: { id: string; status: string; queued_at: string | null; completed_at: string | null } | null
  source_connection_id: string
  source_connection_name: string | null
  source_connector: string | null
  destination_connection_id: string
  destination_connection_name: string | null
  destination_connector: string | null
  reads_from: Place
  writes_to: Place
  succeeded_runs: number
  rows: number
}

export interface DataFlow {
  window: FlowWindow
  since: string
  // Set when the run history kept starts inside the window: besides each pipeline's latest runs,
  // no run before it is kept, so rows moved before it may be missing from the totals.
  history_from: string | null
  pipelines: FlowPipeline[]
}

// A run or a job's SQL step a worker holds now.
export interface ProcessWork {
  kind: 'pipeline' | 'sql_step'
  run_id: string
  status: string
  since: string | null
  pipeline_id: string | null
  pipeline_name: string | null
  job_id: string | null
  job_name: string | null
  job_run_id: string | null
  step_name: string | null
}

// A scheduler or worker process, as its own heartbeat reports it (#583).
export interface Process {
  id: string
  role: 'SCHEDULER' | 'WORKER'
  name: string
  version: string
  started_at: string
  last_seen_at: string
  responding: boolean
  // The process's own resident memory, and the CPU it used since its last heartbeat as a share of
  // one core; null where it could not read one.
  memory_bytes: number | null
  cpu_percent: number | null
  // A scheduler's own account of its loop; null for a worker.
  last_tick_at: string | null
  tick_seconds: number | null
  tick_errors: number | null
  work: ProcessWork[]
}

export interface ProcessQueue {
  waiting: number
  oldest_waiting_since: string | null
  running: number
  sql_steps_waiting: number
  sql_steps_running: number
  alerts_pending: number
  oldest_pending_alert_since: string | null
}

export interface Processes {
  // The database's clock when this was read: every age on the page is measured from it.
  checked_at: string
  silent_after_seconds: number
  processes: Process[]
  queue: ProcessQueue
}

// One hour of the queue wait: the pipeline runs a worker started in it, and how long they had
// waited to be started. Both waits are null for an hour in which none started.
// The windows the Overview counts runs over (the API's RUN_WINDOWS).
export type RunWindow = '1h' | '4h' | '24h'

// The runs queued in one bar of the window, by how each stands now: `failed` counts a
// configuration error too, `active` every run not yet ended.
export interface RunCountBucket {
  at: string
  succeeded: number
  failed: number
  canceled: number
  active: number
}

export interface RunCounts {
  checked_at: string
  window: RunWindow
  // Where the window begins: a list of runs asked from here holds exactly the runs counted.
  since: string
  bucket_seconds: number
  // When the newest run of any time was queued; null before the first run.
  latest_run_at: string | null
  succeeded: number
  failed: number
  canceled: number
  active: number
  buckets: RunCountBucket[]
}

export interface QueueWaitHour {
  at: string
  runs: number
  median_seconds: number | null
  max_seconds: number | null
}

export interface QueueWait {
  checked_at: string
  hours: QueueWaitHour[]
}

export type CloudProvider = 'azure' | 'aws'

// An organization's sign-in to a cloud, which connections can use. Its secret (Azure's client
// secret, AWS's secret access key) is write-only: it is never sent back.
export interface CloudCredential {
  id: string
  name: string
  provider: CloudProvider
  // Azure: directory_id, client_id. AWS: access_key_id, region, and role_arn when one is set.
  settings: Record<string, string>
  // The roles, besides Admin, that may give a connection this credential; null is every role.
  access_teams: string[] | null
  created_at: string
  updated_at: string
}

// What a secret store's form sends: all of it on create and on save.
export interface SecretStoreBody {
  name: string
  settings: Record<string, string>
  sign_in: SecretStore['sign_in']
  cloud_credential_id: string | null
  allowed_names: string[]
  access_teams: string[] | null
}

export interface CloudCredentialTest {
  ok: boolean
  // Who the cloud says signed in.
  identity: string | null
  error: string | null
}

// Where an organization keeps secrets outside Ferryman (Azure Key Vault). Ferryman reads a secret
// from it at each connect, by name, and never writes to it or keeps what it read.
export interface SecretStore {
  id: string
  name: string
  type: 'azure_key_vault'
  // Azure Key Vault: vault, and with the host's identity optionally client_id.
  settings: Record<string, string>
  // The host's own identity (a managed or workload identity), or a cloud credential.
  sign_in: 'host' | 'credential'
  cloud_credential: ConnectionCredential | null
  // The secrets it gives out: names, or prefixes ending in *.
  allowed_names: string[]
  // The teams, besides Admin, that may name its secrets on a connection; null is everyone who can
  // edit connections.
  access_teams: string[] | null
  // The connections with a secret read from it, by name.
  connections: string[]
  created_at: string
  updated_at: string
}

export interface SecretStoreTest {
  ok: boolean
  // The secret that was read as proof; null when only the sign-in was tried. Never its value.
  read: string | null
  error: string | null
}

// A secret store as the connection form offers it.
export interface ConnectionSecretStore {
  id: string
  name: string
  type: string
  allowed_names: string[]
}

// A connection's secret setting that is read from a secret store.
export interface ConnectionStoreSecret {
  setting: string
  store_id: string
  // null once the store is gone.
  store_name: string | null
  secret: string
}

export interface AlertChannel {
  id: string
  name: string
  url_host: string
  format: 'slack' | 'json'
  enabled: boolean
  created_at: string
}

export interface AlertDelivery {
  id: string
  channel_id: string | null
  channel_name: string
  pipeline_id: string | null
  pipeline_name: string | null
  // Whether the pipeline is still there: a delivery outlives it, and its page would not load.
  pipeline_exists: boolean
  event: string
  text: string
  status: 'pending' | 'sent' | 'failed'
  attempts: number
  last_error: string | null
  created_at: string
  sent_at: string | null
}

export interface ApiKey {
  id: string
  name: string
  // The key's first characters, to recognize it; never enough to use it.
  prefix: string
  permissions: string[]
  // The restricted connections the key may use.
  connection_ids: string[]
  // Where the key may be used from: addresses and ranges. Empty means any address.
  allowed_ips: string[]
  created_by: string
  // Who holds the key's current secret: whoever created it, or rotated it last.
  created_by_id: string | null
  created_at: string
  expires_at: string
  last_used_at: string | null
  expired: boolean
}

export interface ApiKeyCreated extends ApiKey {
  // Returned once, by create; only its hash is stored.
  token: string
}

export interface AlertDeliveryPage {
  items: AlertDelivery[]
  total: number
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

// Every API call goes under /api so no request path can collide with a client-side
// route (a hard refresh on /pipelines must return the SPA, not the API's JSON).
// The dev proxy and any prod reverse proxy strip the prefix; API routes are unprefixed.
const API_PREFIX = '/api'

let unauthorized: (() => void) | null = null

// A 401 means the server no longer accepts this session (expiry, logout elsewhere, a
// password reset), so the app should return to sign-in rather than fail page by page.
export function onUnauthorized(handler: () => void): () => void {
  unauthorized = handler
  return () => {
    if (unauthorized === handler) unauthorized = null
  }
}

interface ValidationIssue {
  loc?: (string | number)[]
  msg?: string
}

// FastAPI's 422 detail is a list of issues; new Error(list) rendered "[object Object]".
function detailText(detail: unknown): string | undefined {
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail
      .map((issue: ValidationIssue) => {
        const field = issue.loc?.[issue.loc.length - 1]
        return field !== undefined ? `${field}: ${issue.msg}` : String(issue.msg)
      })
      .join('; ')
  }
  return undefined
}

// What a failure that brought no words of its own is said to be: a proxy's error page (nginx
// answers for an API that is down), and HTTP/2, which has no reason phrase, so `statusText` is
// empty and the failure was shown as nothing at all.
const STATUS_WORDS: Record<number, string> = {
  413: 'This is larger than the server accepts',
  502: "The API can't be reached",
  503: 'The API is not available',
  504: 'The API took too long to answer',
}
const statusWords = (res: Response) =>
  `${STATUS_WORDS[res.status] ?? (res.statusText || 'The server gave no reason')} (HTTP ${res.status})`

// Single sign-on starts with a navigation, not a request: the API answers with a redirect to
// the provider, and comes back to `next`, a path of this app.
export const ssoStartUrl = (next: string) => `${API_PREFIX}/auth/sso/start?next=${encodeURIComponent(next)}`

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${API_PREFIX}${path}`, {
    method,
    credentials: 'include',
    // The API refuses state-changing requests without it (CSRF_HEADER in api/app.py).
    headers: {
      'X-Requested-With': 'XMLHttpRequest',
      ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  if (!res.ok) {
    let detail: string | undefined
    try {
      detail = detailText((await res.json())?.detail)
    } catch {
      /* non-JSON error body */
    }
    if (res.status === 401 && path !== '/auth/login') unauthorized?.()
    throw new ApiError(res.status, detail || statusWords(res))
  }
  if (res.status === 204) return undefined as T
  return (await res.json()) as T
}

export interface StreamFolders {
  // Whole paths, in order.
  folders: string[]
  // `under` is itself a table (a Delta table): it has no folders to choose.
  table: boolean
  // At the top: the stream that reads everything ("*").
  whole: string | null
  // There were more folders than are listed.
  cut: boolean
  pipelines: Record<string, { id: string; name: string }>
}

const namespaceQuery = (namespace?: string) =>
  namespace ? `?namespace=${encodeURIComponent(namespace)}` : ''

const schemaQuery = (namespace?: string, options?: ReadOptions, pipelineId?: string) => {
  const params = new URLSearchParams()
  if (namespace) params.set('namespace', namespace)
  if (options) params.set('options', JSON.stringify(options))
  if (pipelineId) params.set('pipeline_id', pipelineId)
  const query = params.toString()
  return query ? `?${query}` : ''
}

export const api = {
  login: (email: string, password: string) => request<User>('POST', '/auth/login', { email, password }),
  logout: () => request<void>('POST', '/auth/logout'),
  signInMethods: () => request<SignInMethods>('GET', '/auth/methods'),
  me: () => request<User>('GET', '/me'),
  // The account's own display preference; answers as /me does.
  // With `if_unset` the theme is taken only by an account that has none: read the answer.
  // With `account_id` it is refused (409) when the session has become another account's.
  updateMe: (body: {
    theme?: AccountTheme
    background?: AccountBackground
    if_unset?: boolean
    account_id?: string
  }) => request<User>('PATCH', '/me', body),
  changeOwnPassword: (current_password: string, new_password: string) =>
    request<void>('PUT', '/me/password', { current_password, new_password }),
  renameOrganization: (name: string) =>
    request<{ id: string; name: string }>('PATCH', '/organization', { name }),

  // `who`: part of the name of whoever acted. `target`: part of the name the event kept for what
  // it was about. `since` is inclusive, `until` exclusive (ISO times).
  listAudit: (params?: {
    action?: string
    who?: string
    target?: string
    since?: string
    until?: string
    limit?: number
    offset?: number
  }) => {
    const q = new URLSearchParams()
    if (params?.action) q.set('action', params.action)
    if (params?.who) q.set('who', params.who)
    if (params?.target) q.set('target', params.target)
    if (params?.since) q.set('since', params.since)
    if (params?.until) q.set('until', params.until)
    if (params?.limit) q.set('limit', String(params.limit))
    if (params?.offset) q.set('offset', String(params.offset))
    const qs = q.toString()
    return request<AuditPage>('GET', `/audit${qs ? `?${qs}` : ''}`)
  },
  listCloudCredentials: () => request<CloudCredential[]>('GET', '/cloud-credentials'),
  getCloudCredential: (id: string) => request<CloudCredential>('GET', `/cloud-credentials/${id}`),
  cloudCredentialAccessTeams: () => request<AccessTeam[]>('GET', '/cloud-credentials/access-teams'),
  createCloudCredential: (body: {
    name: string
    provider: CloudProvider
    settings: Record<string, string>
    secret: string
    access_teams: string[] | null
  }) => request<CloudCredential>('POST', '/cloud-credentials', body),
  updateCloudCredential: (
    id: string,
    body: {
      name?: string
      settings?: Record<string, string>
      secret?: string
      access_teams?: string[] | null
    },
  ) => request<CloudCredential>('PATCH', `/cloud-credentials/${id}`, body),
  deleteCloudCredential: (id: string) => request<void>('DELETE', `/cloud-credentials/${id}`),
  testCloudCredential: (id: string) => request<CloudCredentialTest>('POST', `/cloud-credentials/${id}/test`),
  listSecretStores: () => request<SecretStore[]>('GET', '/secret-stores'),
  getSecretStore: (id: string) => request<SecretStore>('GET', `/secret-stores/${id}`),
  secretStoreAccessTeams: () => request<AccessTeam[]>('GET', '/secret-stores/access-teams'),
  // The cloud credentials the signed-in user may have a store sign in with.
  secretStoreCloudCredentials: () =>
    request<ConnectionCredential[]>('GET', '/secret-stores/cloud-credentials'),
  createSecretStore: (body: SecretStoreBody & { type: SecretStore['type'] }) =>
    request<SecretStore>('POST', '/secret-stores', body),
  updateSecretStore: (id: string, body: SecretStoreBody) =>
    request<SecretStore>('PATCH', `/secret-stores/${id}`, body),
  deleteSecretStore: (id: string) => request<void>('DELETE', `/secret-stores/${id}`),
  // With a secret's name, reads it as proof; without, only signs in. The value never comes back.
  testSecretStore: (id: string, secretName?: string) =>
    request<SecretStoreTest>(
      'POST',
      `/secret-stores/${id}/test`,
      secretName ? { secret_name: secretName } : {},
    ),
  listAlertChannels: () => request<AlertChannel[]>('GET', '/alerts/channels'),
  createAlertChannel: (body: { name: string; url: string; format: string }) =>
    request<AlertChannel>('POST', '/alerts/channels', body),
  updateAlertChannel: (id: string, body: { url?: string; enabled?: boolean; format?: string }) =>
    request<AlertChannel>('PATCH', `/alerts/channels/${id}`, body),
  deleteAlertChannel: (id: string) => request<void>('DELETE', `/alerts/channels/${id}`),
  testAlertChannel: (id: string) =>
    request<{ ok: boolean; error: string | null }>('POST', `/alerts/channels/${id}/test`),
  listApiKeys: () => request<ApiKey[]>('GET', '/api-keys'),
  apiKeyPermissions: () => request<PermissionInfo[]>('GET', '/api-keys/permissions'),
  createApiKey: (body: {
    name: string
    permissions: string[]
    expires_in_days: number
    connection_ids: string[]
    allowed_ips: string[]
  }) => request<ApiKeyCreated>('POST', '/api-keys', body),
  updateApiKey: (id: string, body: { allowed_ips: string[] }) =>
    request<ApiKey>('PATCH', `/api-keys/${id}`, body),
  rotateApiKey: (id: string, body: { expires_in_days: number }) =>
    request<ApiKeyCreated>('POST', `/api-keys/${id}/rotate`, body),
  revokeApiKey: (id: string) => request<void>('DELETE', `/api-keys/${id}`),
  listAlertDeliveries: (params: { limit: number; offset: number; status?: AlertDelivery['status'] }) =>
    request<AlertDeliveryPage>(
      'GET',
      `/alerts/deliveries?limit=${params.limit}&offset=${params.offset}${
        params.status ? `&status=${params.status}` : ''
      }`,
    ),
  listUsers: () => request<UserRow[]>('GET', '/users'),
  createUser: (body: { email: string; password: string; role: string }) =>
    request<UserRow>('POST', '/users', body),
  updateUser: (id: string, body: { password: string }) => request<UserRow>('PATCH', `/users/${id}`, body),
  setUserRole: (id: string, role: string) => request<UserRow>('PUT', `/users/${id}/role`, { role }),
  deleteUser: (id: string) => request<void>('DELETE', `/users/${id}`),

  listRoles: () => request<Role[]>('GET', '/roles'),
  rolePermissions: () => request<PermissionInfo[]>('GET', '/roles/permissions'),
  createRole: (body: { name: string; description: string | null; permissions: string[] }) =>
    request<Role>('POST', '/roles', body),
  updateRole: (id: string, body: { name?: string; description?: string | null; permissions?: string[] }) =>
    request<Role>('PATCH', `/roles/${id}`, body),
  deleteRole: (id: string) => request<void>('DELETE', `/roles/${id}`),
  listTeams: () => request<Team[]>('GET', '/teams'),
  getTeam: (id: string) => request<Team>('GET', `/teams/${id}`),
  createTeam: (body: { name: string; description: string | null; member_ids: string[] }) =>
    request<Team>('POST', '/teams', body),
  updateTeam: (id: string, body: { name?: string; description?: string | null; member_ids?: string[] }) =>
    request<Team>('PATCH', `/teams/${id}`, body),
  deleteTeam: (id: string) => request<void>('DELETE', `/teams/${id}`),

  catalogConnectors: () => request<ConnectorCatalogEntry[]>('GET', '/catalog/connectors'),

  listConnections: () => request<Connection[]>('GET', '/connections'),
  getConnection: (id: string) => request<Connection>('GET', `/connections/${id}`),
  // cloud_credential_id: a credential to sign in with; null goes back to a password. Omitted on
  // an update keeps what the connection has.
  createConnection: (body: {
    name: string
    roles: ConnectionRole[]
    connector: string
    config: Record<string, unknown>
    access_teams: string[] | null
    max_concurrent_runs?: number | null
    cloud_credential_id?: string | null
  }) => request<Connection>('POST', '/connections', body),
  updateConnection: (
    id: string,
    body: ConnectionChange,
    // A dry run runs every check and says what the change would restart, saving nothing.
    opts: { dryRun?: boolean } = {},
  ) => request<ConnectionUpdated>('PATCH', `/connections/${id}${opts.dryRun ? '?dry_run=true' : ''}`, body),
  accessTeams: () => request<AccessTeam[]>('GET', '/connections/access-teams'),
  // The cloud credentials the signed-in user may give a connection.
  connectionCloudCredentials: () => request<ConnectionCredential[]>('GET', '/connections/cloud-credentials'),
  // The secret stores the signed-in user may name a secret in.
  connectionSecretStores: () => request<ConnectionSecretStore[]>('GET', '/connections/secret-stores'),
  deleteConnection: (id: string) => request<void>('DELETE', `/connections/${id}`),
  testConnection: (id: string) => request<TestResult>('POST', `/connections/${id}/test`),
  // What a save would send, checked and not saved: a new connection's body, or an edit's with the
  // connection it edits.
  checkConnection: (body: {
    connection_id?: string
    connector?: string
    roles?: ConnectionRole[]
    config: Record<string, unknown>
    cloud_credential_id?: string | null
  }) => request<ConnectionCheckResult>('POST', '/connections/check', body),
  setConnectionStatus: (id: string, action: 'pause' | 'resume' | 'disable' | 'enable') =>
    request<Connection>('POST', `/connections/${id}/${action}`),

  catalogOptions: () => request<CatalogOptions>('GET', '/catalog/options'),
  // The namespaces a destination already has, and creating one (returns the list).
  createNamespace: (connId: string, name: string) =>
    request<{ namespaces: string[] }>('POST', `/connections/${connId}/namespaces`, { name }),
  // What the pipelines on a destination connection write, so the wizard can avoid a collision.
  listTargets: (connId: string) =>
    request<{
      targets: { namespace: string | null; table: string; pipeline: { id: string; name: string } }[]
    }>('GET', `/connections/${connId}/targets`),
  // role: which side's, as a connection that is both lists them for either.
  listNamespaces: (connId: string, role: ConnectionRole) =>
    request<{ namespaces: string[] }>(
      'GET',
      `/connections/${connId}/namespaces?role=${encodeURIComponent(role)}`,
    ),
  // The Catalog: a destination namespace's tables, and one table, metadata only.
  // With a prefix: only the tables whose name (a Delta table's path) starts with it, which
  // reaches past a listing that was cut short.
  describeDestinationTable: (connId: string, namespace: string, name: string) =>
    request<DestinationTableInfo>(
      'GET',
      `/connections/${connId}/table?namespace=${encodeURIComponent(namespace)}&name=${encodeURIComponent(name)}`,
    ),
  // `pipelines` names the streams that already have a pipeline in this namespace.
  listStreams: (connId: string, namespace?: string) =>
    request<{ streams: string[]; pipelines: Record<string, { id: string; name: string }> }>(
      'GET',
      `/connections/${connId}/streams${namespaceQuery(namespace)}`,
    ),
  // One level of a source whose streams are folders (`browsable_streams`): the folders directly
  // under `under` whose names start with `search`.
  listStreamFolders: (connId: string, namespace: string | undefined, under: string, search: string) =>
    request<StreamFolders>(
      'GET',
      `/connections/${connId}/stream-folders?${new URLSearchParams({ ...(namespace ? { namespace } : {}), under, search })}`,
    ),
  // pipelineId: the pipeline being edited, whose columns come from what its last run saved;
  // without one the server may answer from a sample (`sampled`).
  streamSchema: (
    connId: string,
    stream: string,
    namespace?: string,
    options?: ReadOptions,
    pipelineId?: string,
  ) =>
    request<StreamSchema>(
      'GET',
      `/connections/${connId}/streams/${encodeURIComponent(stream)}/schema${schemaQuery(namespace, options, pipelineId)}`,
    ),

  listPipelines: () => request<Pipeline[]>('GET', '/pipelines'),
  getPipeline: (id: string) => request<Pipeline>('GET', `/pipelines/${id}`),
  validatePipeline: (body: Record<string, unknown>) =>
    request<ValidateResult>('POST', '/pipelines/validate', body),
  createPipeline: (body: PipelineCreate) => request<Pipeline>('POST', '/pipelines', body),
  updatePipeline: (id: string, body: Record<string, unknown>) =>
    request<Pipeline>('PATCH', `/pipelines/${id}`, body),
  acknowledgeDataLoss: (id: string, losses: DataLoss[]) =>
    request<Pipeline>('POST', `/pipelines/${id}/data-loss/acknowledge`, { losses }),
  triggerRun: (id: string) => request<Run>('POST', `/pipelines/${id}/runs`),
  restartPoints: (id: string) => request<RestartPoint[]>('GET', `/pipelines/${id}/restart-points`),
  setRestart: (id: string, body: { from: 'start' } | { from: 'run'; run_id: string }) =>
    request<Pipeline>('PUT', `/pipelines/${id}/restart`, body),
  cancelRestart: (id: string) => request<Pipeline>('DELETE', `/pipelines/${id}/restart`),
  cancelRun: (id: string) => request<Run>('POST', `/runs/${id}/cancel`),
  pausePipeline: (id: string) => request<Pipeline>('POST', `/pipelines/${id}/pause`),
  resumePipeline: (id: string) => request<Pipeline>('POST', `/pipelines/${id}/resume`),
  disablePipeline: (id: string) => request<Pipeline>('POST', `/pipelines/${id}/disable`),
  enablePipeline: (id: string) => request<Pipeline>('POST', `/pipelines/${id}/enable`),
  deletePipeline: (id: string, dropTable: boolean) =>
    request<{ warnings?: string[] } | undefined>(
      'DELETE',
      `/pipelines/${id}?drop_destination_table=${dropTable}`,
    ),

  listJobs: () => request<Job[]>('GET', '/jobs'),
  getJob: (id: string) => request<Job>('GET', `/jobs/${id}`),
  createJob: (body: JobBody) => request<Job>('POST', '/jobs', body),
  updateJob: (id: string, body: Partial<JobBody>) => request<Job>('PATCH', `/jobs/${id}`, body),
  deleteJob: (id: string) => request<void>('DELETE', `/jobs/${id}`),
  pauseJob: (id: string) => request<Job>('POST', `/jobs/${id}/pause`),
  resumeJob: (id: string) => request<Job>('POST', `/jobs/${id}/resume`),
  // `parameters`: values for this run alone, by name, in place of the job's defaults.
  triggerJobRun: (id: string, fromStep?: number, parameters?: Record<string, string | null>) =>
    request<JobRun>(
      'POST',
      `/jobs/${id}/runs`,
      fromStep || parameters
        ? { ...(fromStep ? { from_step: fromStep } : {}), ...(parameters ? { parameters } : {}) }
        : undefined,
    ),
  listJobRuns: (id: string, params?: { limit?: number; offset?: number }) => {
    const q = new URLSearchParams()
    if (params?.limit) q.set('limit', String(params.limit))
    if (params?.offset) q.set('offset', String(params.offset))
    const qs = q.toString()
    return request<JobRunPage>('GET', `/jobs/${id}/runs${qs ? `?${qs}` : ''}`)
  },
  getJobRun: (id: string) => request<JobRun>('GET', `/job-runs/${id}`),
  retryJobRun: (id: string) => request<JobRun>('POST', `/job-runs/${id}/retry`),
  cancelJobRun: (id: string) => request<JobRun>('POST', `/job-runs/${id}/cancel`),

  listRuns: (params?: {
    pipeline_id?: string
    job_run_id?: string
    status?: string[]
    limit?: number
    offset?: number
    // From this instant up to, not including, that one, by when a run was queued.
    queuedAfter?: string
    queuedBefore?: string
  }) => {
    const q = new URLSearchParams()
    if (params?.pipeline_id) q.set('pipeline_id', params.pipeline_id)
    if (params?.job_run_id) q.set('job_run_id', params.job_run_id)
    for (const s of params?.status ?? []) q.append('status', s)
    if (params?.limit) q.set('limit', String(params.limit))
    if (params?.offset) q.set('offset', String(params.offset))
    if (params?.queuedAfter) q.set('queued_after', params.queuedAfter)
    if (params?.queuedBefore) q.set('queued_before', params.queuedBefore)
    const qs = q.toString()
    return request<RunPage>('GET', `/runs${qs ? `?${qs}` : ''}`)
  },
  pipelineStats: (id: string) => request<RunStats>('GET', `/pipelines/${id}/stats`),
  runStats: () => request<RunStats>('GET', '/runs/stats'),
  runCounts: (window: RunWindow) => request<RunCounts>('GET', `/runs/counts?window=${window}`),
  dataFlow: (window: FlowWindow) => request<DataFlow>('GET', `/flow?window=${window}`),
  processes: () => request<Processes>('GET', '/processes'),
  queueWait: () => request<QueueWait>('GET', '/processes/queue-wait'),
  pipelineSchemaChanges: (id: string, params?: { limit?: number; offset?: number }) => {
    const q = new URLSearchParams()
    if (params?.limit) q.set('limit', String(params.limit))
    if (params?.offset) q.set('offset', String(params.offset))
    const qs = q.toString()
    return request<SchemaChangePage>('GET', `/pipelines/${id}/schema-changes${qs ? `?${qs}` : ''}`)
  },
  getRun: (id: string) => request<Run>('GET', `/runs/${id}`),
  pipelineRuns: (
    id: string,
    params?: {
      status?: string[]
      limit?: number
      offset?: number
      queuedAfter?: string
      queuedBefore?: string
      // Only runs that read at least so many rows and worked at least so many seconds: what
      // the charts' rated runs are asked by.
      minRows?: number
      minSeconds?: number
    },
  ) => {
    const q = new URLSearchParams()
    for (const s of params?.status ?? []) q.append('status', s)
    if (params?.limit) q.set('limit', String(params.limit))
    if (params?.offset) q.set('offset', String(params.offset))
    if (params?.queuedAfter) q.set('queued_after', params.queuedAfter)
    if (params?.queuedBefore) q.set('queued_before', params.queuedBefore)
    if (params?.minRows !== undefined) q.set('min_rows', String(params.minRows))
    if (params?.minSeconds !== undefined) q.set('min_seconds', String(params.minSeconds))
    const qs = q.toString()
    return request<RunPage>('GET', `/pipelines/${id}/runs${qs ? `?${qs}` : ''}`)
  },
}
