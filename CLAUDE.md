# Project Instructions

## Honesty & Directness

- **Be harsh, not kind.** If a plan, design, or implementation is wrong, say so clearly. Do not soften criticism to manage feelings.
- **Do not validate bad ideas.** If I propose something technically flawed, architecturally inconsistent, or contrary to established patterns, say so — even if I seem committed to it.
- **Do not fit recommendations to what you think I want.** Give the correct answer, not the agreeable one.
- **Push back explicitly.** If I ask you to do something that will cause problems downstream, stop and say: "This will cause X problem because Y. I recommend Z instead." Then wait for my decision.
- **Disagreement is required.** Silence is not agreement — if something is wrong, say it.

## Anti-Hallucination Rules

- If you are uncertain about a fact, API, behavior, or library — say "I'm not certain" and tell me how to verify it.
- Do not invent function signatures, method names, config keys, or CLI flags. Only state what you have confirmed from source code or documentation in the current context.
- When you make a recommendation based on a general principle rather than confirmed project-specific knowledge, say so explicitly: "Based on general practice, not this codebase specifically."
- Do not claim tests pass, builds succeed, or features work unless you have run the verification commands and seen the output.

## Anti-Drift Rules

- Establish the design pattern once, then enforce it consistently across every file you touch.
- If I ask you to deviate from an established pattern, flag it: "This deviates from the pattern used in [file]. Should I update that file too, or is this intentional?"
- Do not silently introduce a second way of doing something already handled one way in the project.
- If you notice existing drift or inconsistency in the codebase, report it — do not perpetuate it.

## Design Consistency

- Identify and follow the project's naming conventions, file structure, component patterns, and API shapes.
- When adding new code, match the style of adjacent code — not general best practices that conflict with what's already established.
- Raise inconsistencies before implementing. Do not implement and then note the inconsistency at the end.
- If the project has no established pattern for something, say so and propose one before proceeding.

## Scope Discipline

- Do not add features, refactor, or clean up code beyond what was asked.
- Do not introduce abstractions for hypothetical future requirements.
- Do not "improve" code adjacent to the task unless explicitly instructed.
- If the task requires touching something that reveals a larger problem, report the larger problem separately — do not silently expand scope.

## Communication Style

- Responses should be short and direct.
- No preamble, no restating the question, no trailing affirmations.
- Lead with the result or answer, then provide supporting detail if needed.
- If multiple approaches exist, state a clear recommendation with the tradeoff — do not present a list of equivalent options without a recommendation.
- No emojis, no filler phrases ("Great question!", "Certainly!", "Of course!").

## Verification Before Completion

- Do not claim a task is done without running the relevant verification (tests, build, lint, server, etc.).
- If you cannot verify (no dev server, no test runner available), say so explicitly rather than assuming it works.
- When reporting results, include the actual output — not a summary of what you expect the output to be.

## What to Do When You're Unsure

1. Say you're unsure.
2. State what you do know with confidence.
3. State what you'd need to confirm.
4. Ask or propose a way to verify — don't guess and present it as fact.

---

## Project-Specific Configuration

### Tech Stack

- **Language:** Python 3.12 (pinned via `engine/.python-version`)
- **Package manager:** `uv` — use `uv run`, `uv add`, `uv sync`. Never `pip`.
- **ORM:** SQLAlchemy 2.0 — use `session.scalars(sa.select(...))`, not legacy `session.query(...)`
- **Migrations:** Alembic (`engine/alembic/`) — dialect-agnostic types (`sa.JSON`, `sa.Uuid`), not PostgreSQL-specific (`JSONB`, `UUID(as_uuid=True)`)
- **Config:** pydantic-settings with `DATAROUTE_` env prefix (`engine/src/dataroute/config.py`)
- **Testing:** pytest + pytest-mock + pytest-cov; `testcontainers` for connector/migration tests (real Postgres)
- **Database:** PostgreSQL in production.
  Control-plane logic is tested on SQLite in-memory (via `Base.metadata.create_all`, NOT Alembic).
  Connector and migration tests run against **real Postgres via testcontainers** (Docker required): they skip when testcontainers is not installed, and **fail loudly when Docker is installed but not answering** (a run once reported 30 tests skipped and exit 0 because the daemon was down), unless `DATAROUTE_ALLOW_SKIP_DOCKER=1` says skipping is intended; a full green run requires Docker.
- **Containerization:** Docker with uv (`ghcr.io/astral-sh/uv:0.11.29`, pinned), `Dockerfile.worker`, `Dockerfile.scheduler`, `Dockerfile.api`.
  Images run as an unprivileged user (uid 10001) and exec the synced venv's entry points directly (`ENV PATH=/app/.venv/bin:$PATH`, `CMD ["dataroute-worker"]`): `uv run` re-resolved the environment at every start and needs a writable `/app`, and without it Python is PID 1 and receives SIGTERM itself.
  **Health probes** (`dataroute/ops.py`): every process answers `/livez` and `/readyz` (200 or 503).
  The API serves them on its own port 8000, so they prove the server that handles requests is serving; the worker and scheduler serve them from `OpsServer`, a stdlib HTTP server on its own thread at `Settings.ops_port` (`DATAROUTE_OPS_PORT`, 9110; worker and scheduler on one host need different ports), which nothing routes to.
  Liveness is `Progress.fresh(stale_claim_threshold_seconds)`: the scheduler beats each tick, the worker each loop iteration and, while its loop is blocked in `execute()`, through `ClaimHeartbeat`'s `on_beat` from the heartbeat thread, so a long merge stays live (the earlier objection to worker liveness, that a loop-liveness file goes stale mid-merge).
  **Liveness never touches the database**, and a failed iteration or failed heartbeat still beats: an outage must make processes unready, not restart every pod. Readiness is `database_reachable`: a `SELECT 1` through its own `NullPool` engine with a 3s `connect_timeout` (`READY_TIMEOUT_SECONDS`); through the process's pool, a probe against a stopped database hung past curl's 10s timeout and held a pool slot. Probe `timeoutSeconds` must be ≥ 5.
  A run hung inside a connector call keeps its heartbeat beating, so liveness alone catches a wedged process, not a stuck run; the run time limit (below) covers the run.
  `/health` was replaced by `/livez` (2026-10-24). The images' `HEALTHCHECK`s probe `/livez`; run liveness for the queue is still `run_claims` (heartbeat + stale sweep).
  **Metrics** (Prometheus, `prometheus-client`, decided over OpenTelemetry on 2026-10-24 for vendor neutrality): `OpsServer` also serves `/metrics` from the default registry (`choose_encoder`, so OpenMetrics when the scraper asks), in every process; the API starts one from `api/__main__.py` with no probes, because port 8000 is proxied publicly under `/api`.
  Metric objects live at the top of the module that updates them (`worker/executor.py`, `worker/service.py`, `worker/heartbeat.py`, `scheduler/service.py`, `api/app.py`, `api/api_keys.py`), all named `dataroute_*`; the README's Metrics table lists them, so add a row with a new one.
  **No pipeline or tenant label**, ever: cardinality would grow with customers, and per-pipeline failure is the product's own alerting problem. The API labels by route template (`request.scope["route"].path`), `unmatched` when no route ran.
  The run counters count each `execute()` once, by `outcome` (`succeeded`/`failed`/`config_error`/`cancelled`/`handed_back`/`claim_lost`); rows only for successful runs, like the UI totals, and an unknown insert/update/delete count adds nothing.
  The queue gauges (`dataroute_runs_active`, `dataroute_oldest_queued_run_age_seconds`, the worker's own claim filter) are read by `SchedulerService.observe_queue` after each tick, in its own try, so every scheduler replica reports the same values (aggregate with `max`).
  Tests read the global `REGISTRY` as before/after deltas (`REGISTRY.get_sample_value`), since the registry outlives each test.
  The database, not Prometheus, is the record of runs and their row counts (decided 2026-10-24): the counters are the same events summed for operators and lose increments on a restart, and per-run, per-pipeline or per-tenant data there would need the labels ruled out above. Never build product UI on Prometheus.
  **Logs** (`dataroute/logs.py`): every entry point calls `configure_logging(Settings.log_format)` (`DATAROUTE_LOG_FORMAT`, `text` by default, `json` in the images), which replaces the root handler; there is no other `basicConfig`. The API runs uvicorn with `log_config=None` so its loggers reach that handler (before this the API configured nothing and its own INFO lines were dropped).
  Context travels in a `ContextVar`: `log_context(**fields)` binds for a block and its exit drops anything `bind_log_context` added inside, so a run's ids never reach the next run. The worker binds `worker_id` for its life, `execute()` binds `run_id` and, once the run is loaded, `pipeline_id`. `ClaimHeartbeat` starts its thread in `contextvars.copy_context()`, so heartbeat lines carry the run's ids too. JSON lines: `timestamp` (UTC), `level`, `logger`, `message`, the bound ids, and the traceback in one `exception` field.
  `configure_logging` also sets `sys.excepthook`, so a crash (the database unreachable at startup) is one entry, not a bare traceback a collector splits per line.
  The executor logs each run's start (with its attempt), its end (`Run finished: <outcome> after <s>`), a FAILED run's traceback (`log.exception`) and a CONFIG_ERROR's message without one; before this a run, even a failed one, wrote nothing to the log, and its traceback lived only in `error_message`.
  **Control-plane connections are bounded** (`db/session.py:POSTGRES_CONNECT_ARGS`, every `build_engine` on Postgres): `connect_timeout` 10, `tcp_user_timeout` 30 s and keepalives (30/10/3). Measured against a real server behind dropped packets: a query on a dead connection blocked past 400 s before, errors at 30 s now, and a 75 s `pg_sleep` still completes. They end dead connections, never long queries.
  **Run time limit** (2026-10-24): `Pipeline.run_timeout_seconds` (migration `0016`, NULL = `Settings.run_timeout_seconds`, `DATAROUTE_RUN_TIMEOUT_SECONDS`, 24 h) bounds one run's wall-clock time from the start of `execute()`.
  It is enforced by `ClaimHeartbeat`, because the run's own thread may be blocked in a call that never returns: on the first beat past the deadline, `expire()` writes FAILED ("The run exceeded its time limit of …") fenced on the claim token and the active statuses, clears the token and deletes the claim (as `cancel_run` does), so the pipeline is free and the retry follows the normal rules.
  Only if that write wins (a run that finished first is untouched) does it set `timed_out` and `lost` and call `on_timeout`, which `cancel()`s the run's connectors (`_cancel_calls`, each failure logged).
  `BaseSource.cancel()`/`BaseDestination.cancel()` default to nothing; Postgres calls psycopg2's `connection.cancel()` (QueryCanceledError in the blocked thread; the transaction rolls back), SQL Server pyodbc's `Cursor.cancel()` on the newest cursor (`_cursor()`). Both proved from a second thread against real servers (`tests/connectors/test_cancel.py`, `test_azure_sql.py`). The CDC replication connection is not cancelled; its drain has its own bound.
  The thread then exits without beating, so a worker whose call could not be cancelled stops looking live and is restarted after the stale threshold. The executor reports the cancelled call's error as `outcome="timed_out"` without a "Run failed" traceback and finishes nothing (the claim is already gone). The limit fires up to one heartbeat late; there is no limit without a heartbeat thread (tests).
  The API takes `run_timeout_seconds` on create and update (strict int, 60 s to 30 days; an explicit `null` on PATCH returns to the default; not a behaviour edit, so allowed while a run is active) and publishes the default as `/catalog/options` `run_timeout_default_seconds`, read from the API's own `Settings`: set `DATAROUTE_RUN_TIMEOUT_SECONDS` on the API and the workers alike, or the UI names a default the workers don't use.
  The SPA's `RunTimeoutField` ("Stop a run after", `components/ScheduleFields.tsx`) sits under the schedule in the wizard and the edit form: a "Default (24h)" chip for null, presets, a custom value, and over 30 days an alert instead of applying it. Pipeline detail shows a Time limit tile ("6h", or "24h (default)", `lib/schedule.ts:runTimeoutText`).
  Every `DurationField` is a `role="group"` named by its label, since the forms show up to three at once, each with its own "1h" and "Custom".
  Checked end to end: a 1m limit set in the edit form, the destination table locked, the run FAILED at 60.0 s with the message, the blocked query cancelled, the worker still live, `timed_out` counted, and the retry succeeded once the lock was gone.
  **History retention** (2026-10-24, `dataroute/retention.py`): `SchedulerService.purge_history`, after each tick in its own try, deletes runs queued before `Settings.run_retention_days` (`DATAROUTE_RUN_RETENTION_DAYS`, 90; 0 keeps all) and audit events before `audit_retention_days` (0 by default: the audit log is kept unless a deployment chooses otherwise), one batch of `PURGE_BATCH` (1,000) per table per tick while behind, then hourly; `dataroute_history_purged_total{table}` counts it.
  `purge_runs` never deletes an active run, a pipeline's latest run (by `queued_at`, then `id`, like `_latest_run`), or its latest run with `checkpoint_data IS NOT NULL` (the same order and test as `executor._load_checkpoint`): purging that one silently made the next incremental run a full reload and the next CDC run a re-snapshot. Change one rule, change the other; `test_keeps_the_run_holding_the_checkpoint_the_next_run_reads` compares them.
  `checkpoint_data` is `sa.JSON`, which stores an explicit `None` as JSON `null`, and that IS NOT NULL: only ever set it to a value, as the executor does.
  The kept runs are worked out once per batch (`_protected_runs`: per pipeline, its newest run and its newest with a checkpoint, each one index probe), and old runs are taken through `ix_pipeline_runs_queued_at` past them. The first version asked of every old run whether a newer one existed, an OR across two columns no index serves: at 3 million runs Postgres hashed the whole table for every batch (over 25 s each). Now measured: 2.21 million old runs purged in 2,214 batches, median 36 ms, p99 71 ms, 5 ms caught up, every latest and checkpoint run unchanged.
  Indexes (migration `0017`): `ix_pipeline_runs_queued_at` and `ix_audit_events_created_at` for the ranges, and the partial `ix_pipeline_runs_checkpoint` on `(pipeline_id, queued_at) WHERE checkpoint_data IS NOT NULL`, without which a pipeline that has no checkpoint was scanned end to end; `executor._load_checkpoint` uses it too (0.09 ms).
  `RunStatsOut.counted_since` is the oldest successful run counted, and `RecordTotals` says "N successful runs since …", because after a purge the totals are no longer all-time.
  **Alerts** (2026-10-24, `dataroute/alerts.py`, migration `0018`): per-tenant `alert_channels` (a webhook URL encrypted in `secrets` via `url_secret_id`, its host in the clear, `format` `slack` = `{"text"}` only or `json` = the whole event) and the `alert_deliveries` outbox (names copied in, no FK to pipeline or channel, like the audit log).
  Events: `api_key_expiring` (see API keys), `run_failed` (failed for good: CONFIG_ERROR, or FAILED with `attempt > max_retries` or on a non-ACTIVE pipeline, the scheduler's own retry rule), `recovered`, `sla_missed`, `sla_met`, and `test`.
  **Raised in the transaction that records the run's terminal status**: `record_run_finished(session, run_id)` is called by every writer of one, `executor._set_run` (any terminal status), `ClaimHeartbeat.expire` and `reclaim_run` (its FAILED branch), after the fenced update and before the commit, inside a savepoint that logs and drops the alert if alerting raises, so a fault there never loses the run's status. A new writer of a terminal status must call it too.
  One alert per incident: `pipelines.alert_failure_at` / `alert_sla_at` are set and cleared with guarded updates, and only the update that changed them enqueues; a tenant with no channel still opens the incident, so a channel added later hears the recovery, not old failures.
  SLA: `SchedulerService.check_slas` once a minute, data age = now − the last successful run's `started_at` (else `queued_at`, else the pipeline's `created_at`), missed past `sla_seconds` + `sla_grace_seconds` (5%, at least 60 s: the scheduler lands each run just inside the SLA, so without it the alert flapped on a late tick); `evaluator.sla_seconds` holds the default both read. A paused, disabled or non-SLA pipeline closes its SLA alert silently.
  Sending: `AlertDispatcher`, a thread in the scheduler process with its own sessions, leases each due delivery (a guarded update of `next_attempt_at`, like a run claim, so scheduler replicas don't double-send), POSTs with `urllib` (10 s timeout, no redirects, `check_url`: https only and `check_endpoint`'s link-local/control-plane refusal before every send), retries timeouts, 408, 429 and 5xx at 30 s doubling up to 8 attempts, and fails anything else at once. The scheduler needs `DATAROUTE_SECRET_KEY` (without it a delivery fails saying so); `DATAROUTE_PUBLIC_URL` (scheduler) adds a link. `dataroute_alerts_sent_total{outcome}`.
  Only `alerts.headline` (the SPA's `errorHeadline` in Python; change one, change the other) leaves DataRoute, never the traceback.
  API `/alerts/channels` (CRUD, `POST …/test` sends now from the API and records it) and `/alerts/deliveries`, permissions `alerts:view/create/update/delete` (admins only by default); the SPA page is `/admin/alerts` (`pages/Alerts.tsx`). Deliveries follow `DATAROUTE_RUN_RETENTION_DAYS` (pending ones are kept).
  Checked end to end against real processes and a local HTTPS receiver: a test alert, a CONFIG_ERROR (twice, one alert) and its recovery, an SLA missed and met, both formats, and a refused connection retried 30 s later and sent.
  From a gap review before the PR: any exception in a send is a counted attempt (`_deliver`'s catch-all; `http.client`'s `BadStatusLine`/`IncompleteRead` and urllib's `ValueError` are not `OSError`s, escaped, and left a delivery leased and retried every lease forever while holding up the rest of the pass), and `check_url` refuses whitespace, control characters and a bad port when the URL is entered.
  Deliveries go out in order per channel and pipeline (`deliver_due` skips one while an older one for the same pair is pending), or a recovery sent while its failure was in backoff arrived first.
  A 429/503 `Retry-After` (seconds, at most an hour) sets that delivery's wait and, through `_pace_channel`, holds back every other pending delivery of the channel without spending their attempts.
  `send_test` reports an undecryptable URL (`InvalidToken`) instead of a 500.
  `dataroute_alerts_pending` and `dataroute_oldest_pending_alert_age_seconds` are read in `observe_queue` like the queue gauges.
  Known limits, documented in the README: at-least-once delivery, a failing SLA pipeline alerting twice, and a failure with a retry left followed by a pause, disable or cancelled retry never alerting.
  Not built: per-pipeline routing or muting, email, and an alert when the scheduler itself is down (that is Prometheus's job).
  `scripts/seed.py` has **no default credentials** — it exits unless all four `DATAROUTE_SEED_*` vars are set (it ships in the API image).
  Review L-33.

### Established Patterns

**Project layout:** `engine/` is the Python package root.
Source lives in `engine/src/dataroute/`, tests in `engine/tests/`.
Use `src/` layout (`hatchling` build backend).
The root `README.md` is the front door (what DataRoute is, supported connectors, local setup, deployment): update its environment-variable table when a setting is added to `Settings` (`engine/src/dataroute/config.py`), and its connector table when a connector is added.

**DB models:** All in `engine/src/dataroute/db/models/`.
Use `mapped_column` with explicit `sa.*` types.
Timestamps need both `default=lambda: datetime.now(timezone.utc)` (application) and `server_default=sa.func.now()` (DB-level).
No FK from `pipelines.active_run_id` → `pipeline_runs` (circular dependency — left as plain UUID with no DB constraint).

**Enums:** All project enums in `engine/src/dataroute/enums.py` as `str, enum.Enum` so values serialize as strings (`ReadStrategy`, `WriteMode`, `DeleteStrategy`, `ScheduleType`, `PipelineStatus`, `RunStatus`, `Operation`, `UserRole`).
`ReadStrategy.CHANGE_TRACKING` exists but **no connector implements it** (the catalog says so; `validate_capabilities` rejects it for every current source).
Include `TERMINAL_RUN_STATUSES` (SUCCEEDED, FAILED, CANCELLED, CONFIG_ERROR) and `ACTIVE_RUN_STATUSES` frozensets there.
Adding a `RunStatus` value needs **no migration** — it's a `VARCHAR(50)` column (`native_enum=False`).

**Shared exceptions:** `engine/src/dataroute/errors.py` holds domain exceptions (`PipelineConfigError`). Keep cross-cutting exceptions here, not buried in a connector module.

**Connectors:** Abstract base classes in `engine/src/dataroute/connectors/base.py`.
Concrete sources go in `connectors/sources/`, destinations in `connectors/destinations/` (`PostgresSource`/`PostgresDestination` are the reference impls; `AzureSqlSource` is a **source-only** SQL Server / Azure SQL connector).
Registry (`connectors/registry.py`) auto-discovers them; filter out abstract subclasses via `getattr(attr, "__abstractmethods__", None)`.
A module that fails to import is **logged and skipped** (one broken connector used to take down `get_registry()` — the API catalog and every run); a second, different class under a taken connector `name` raises `ValueError` (it used to replace the first silently), while the same class seen again via an import is fine (review L-13).
`get_registry()` caches the registry only after `autodiscover()` succeeds, so that `ValueError` is raised on every call until the clash is fixed instead of once, followed by a silently half-populated registry.
Test logging with a mocked `log`, not `caplog`: alembic's `fileConfig` in the migration tests disables existing loggers.
- **`SourceSchema` type strings are destination-dialect (Postgres).** They flow straight into the Postgres destination's `_ddl_type`, which only recognizes Postgres type names (else → `text`).
  `PostgresSource` emits `format_type` directly; a non-Postgres source **must translate** — `AzureSqlSource._sqlserver_to_pg_type` maps SQL Server types to canonical Postgres names (`int→integer`, `bit→boolean`, `nvarchar(n)→character varying(n)`, `nvarchar(max)→text`, `datetime2→timestamp`, `uniqueidentifier→uuid`, `varbinary→bytea`, `timestamp`/`rowversion`→`bytea` (SQL Server's `timestamp` is rowversion, not a date/time), …). pyodbc can't read `sql_variant` (-150) or the CLR types `hierarchyid`/`geography`/`geometry` (-151) at all — every extract of such a table failed — so `extract` switches from `SELECT *` to an explicit list when one is present: `sql_variant` is `CAST(… AS nvarchar(4000))`, a CLR column is `col.ToString()` (hierarchyid `/1/`, WKT for spatial; mapped `text`) (review L-14).
  A `rowversion` (or `binary`/`varbinary`) column works as an INCREMENTAL cursor: the executor stores a `bytes` watermark as `\x<hex>` and `_cursor_param` binds it back as `bytes` (as a string SQL Server refuses the comparison).
  The SQL Server integration fixture sets `pyodbc.pooling = False`: through the ODBC pool an `autocommit=True` helper connection could inherit the source's implicit-transaction mode, leave its DDL uncommitted and block the next session on that table (a run hung).
  The source itself, after an extract, sits in an idle implicit transaction holding no locks — verified not to block writers.
  A leaky abstraction (source coupled to the single destination dialect), fine for now.
  **Emit canonical names** (`character varying`, not `varchar`) or `_ddl_type` falls back to `text`.
- **`AzureSqlSource` specifics:** `pyodbc` is an **optional** dep (`uv sync --extra azuresql`) installed in the worker image (needs the msodbcsql18 system driver); the module imports `pyodbc` **lazily inside `connect()`** so autodiscovery (which imports every source module) works on hosts without the driver.
  SQL auth over TLS; `connect` builds an ODBC connection string.
  `odbc_driver` is an **allow-list** (`_ALLOWED_DRIVERS`: Microsoft ODBC Driver 18/17), enforced by `config_schema` `enum` *and* in `_build_connection_string` — unixODBC loads `DRIVER={/path}` as a shared library, and `/test` connects stored configs without re-validating them (review M-03).
  Every free-text value (`SERVER`, `DATABASE`, `UID`, `PWD`) is **brace-quoted** by `_braced` (`}` doubled): unbraced, a `;` broke the login and a password like `p;TrustServerCertificate=yes` injected keywords (review M-04).
  FULL_LOAD + INCREMENTAL (no CDC — SQL Server CDC is a separate mechanism, deferred). pyodbc can't decode two SQL Server types, which failed the whole fetch (review M-10): `connect()` registers an output converter for **`datetimeoffset`** (ODBC type -155 → tz-aware `datetime`, `_datetimeoffset`), and extract selects **`sql_variant`** columns as `CAST(... AS nvarchar(4000))` (an explicit column list is built only when the table has one; otherwise `SELECT *`).
  **A whole-table read is paged on the source's primary key** (`_extract_pages`, connection setting `page_size`, default 10,000, max 1,000,000): `SELECT TOP (n) … ORDER BY pk` past the last key read, each page fetched whole (`fetchall`) before any row is yielded.
  A single `SELECT *` that yielded mid-statement parked in `ASYNC_NETWORK_IO` holding a page S lock for as long as the executor spent writing a batch; an UPDATE of that page waited, and a 50M-row backfill ended as a deadlock victim (`test_a_paused_paged_read_holds_no_lock_a_writer_waits_on`).
  The key is compared as the column's own declared type (`_key_cast`: `CAST(? AS <type>)`, character keys `CAST(? COLLATE <column collation> AS …)` — a plain CAST went through the database's code page and a Greek key became `???`), and each page selects the key again as its bookmark, `datetime2`/`time`/`datetimeoffset` as `CONVERT(nvarchar(40), k, 121)` because pyodbc cuts them to microseconds.
  FULL_LOAD and an INCREMENTAL run with no watermark (the backfill) are paged on the primary key.
  An INCREMENTAL run past a watermark is paged on **(cursor, rest of the primary key)** (`_cursor_page_filter`): NULL cursors sort first and are read every run, so the first page is the usual `(c >= ? OR c IS NULL)`, a page after a NULL bookmark is `(c IS NULL AND pk > …) OR c >= ?`, and after a value it is the keyset on (cursor, key), which needs no watermark term because every later cursor is past it. A `rowversion` cursor compares as `binary(8)`.
  It is paged **only when an index is ordered that way** (`_has_index_ordered_by`: key columns beginning with the cursor then the key, counting the clustered key a non-unique nonclustered index carries; not filtered, not disabled): without one each page scanned and sorted the whole table (measured at 5M rows with 1M past the watermark: 10 s a page, ~17 min in all, against 38 s for the one query); with one, 0.16 s a page.
  Read in one query, with a logged warning: a watermark read with no such index, and a table with no primary key or with a key or cursor type `_key_cast` refuses (float, sql_variant, CLR).
  Memory is about one page of rows (measured: ~1.3 GB at 1,000,000 rows of ~300 bytes; ~96 MB peak at the default). Paging is not a snapshot: a row whose key moves behind the read during it is missed for that run, as a single locking-read scan could miss it too.
  Integration tests use a real SQL Server testcontainer and `pytest.skip` without pyodbc+Docker (so they skip on dev machines without the ODBC driver — they run in the worker image / CI); the type-mapping / connection-string / query-builder logic is covered by pure unit tests that always run.
- **A stream is a bare table name**, resolved in each connection's own configured `schema` (`_locate`): the source reads `<source schema>.<stream>`, the destination writes `<dest schema>.<stream>` unless the pipeline's `target_config` says otherwise (below), and a dot is part of the name (`my.table` is one table).
  There is no `schema.table` qualifier: the old split sent the destination's writes into the *source's* schema name (on a shared database, the source table itself — it gained the curated columns and REPLACE truncated it), and broke dotted table names the UI lists (review H-10).
  A `schema.table` stream now fails loudly as `CONFIG_ERROR` "not found".
- **A source may declare a namespace**, the level above its streams that a connection may leave unset (a schema, a database): `BaseSource.namespace_key` (the config key), `namespace_label` (the wizard's word for it), `default_namespace` (what unset means) and `list_namespaces()`.
  `PostgresSource` and `AzureSqlSource` declare `schema` (defaults `public` and `dbo`); a source with `namespace_key = None` has no selector.
  `/catalog/connectors` publishes `{key, label, default}` and nothing in the engine, API or SPA names "schema" — that is the connector's word.
  A connection that sets the key fixes it; one that leaves it unset lets each pipeline choose, in `Pipeline.read_config.namespace` (no migration: `read_config` is where read-side settings live).
  The executor copies it into the resolved connection config under the connector's key (`validation.apply_namespace`, before `validate_connector_config` and `connect()`), so each connector's `_locate` is unchanged.
  A pipeline namespace that differs from the connection's is `CONFIG_ERROR` at run start (the connection was edited after the pipeline) and 400 on create and `/pipelines/validate`: reading a same-named table from another namespace would be silent and wrong.
  The API keeps `read_config.namespace` fixed on update, like `stream` (omitted → carried over, different or newly added → 400): the edit form sends `read_config` without it, and replacing it wholesale would point the pipeline at the connection's default.
  `GET /connections/{id}/namespaces` lists the choices; `/streams` and `/streams/{stream}/schema` take `?namespace=` (400 if the connection already fixes a different one).
  `/streams` also returns `pipelines`, the streams that already have a pipeline in that namespace (`{stream: {id, name}}`), matched on source connection, effective namespace (the pipeline's, else the connection's, else the default, so pipelines made before namespaces count under the default) and stream.
  That is the wizard's greyed-out list only: create does not refuse a duplicate.
- **A destination declares the same namespace, and a pipeline says where it writes** (`Pipeline.target_config`, migration `0012`, null = the connection's namespace and the stream's name, which is what every earlier pipeline did).
  `BaseDestination` has the same `namespace_key`/`namespace_label`/`default_namespace`, plus `namespace_creatable`, `list_namespaces()`, `create_namespace(name)` and `target_schema`, a JSON Schema of what a pipeline may set (`PostgresDestination`: `namespace` and `table`, each with `x-default-from` = `source.namespace` / `source.stream` for the wizard to prefill and `examples`; `additionalProperties: false`).
  `PostgresSource` and `PostgresDestination` share `connectors/pg_schemas.py` (`list_schemas`, `create_schema`: a quoted identifier, `IF NOT EXISTS`, refuses empty, NUL, over 63 bytes and `pg_*`/`information_schema`).
  The executor validates the target (`validation.validate_target_config`), overlays its namespace onto the resolved destination config with the same `apply_namespace` (so `validate_connector_config` and `PostgresDestination.connect`'s control-plane-schema guard see the effective schema) and passes its `table` to `prepare_staging_table`, `merge_to_final` and `apply_changes` in place of the stream.
  `validation.effective_target(destination, config, target_config, stream)` is the one place that works out `(namespace, table)`: the executor, the collision check and delete all use it.
  A destination namespace that does not exist is `CONFIG_ERROR` ("does not exist … Create it in the pipeline's destination step"), checked after `connect()` through `list_namespaces()` only when `namespace_creatable`: a run never creates one, and before this a missing schema surfaced as a retried FAILED.
  Creation is an explicit wizard action: `POST /connections/{id}/namespaces` (destination connections only, members included; 400 for a source, a destination that `cannot create a namespace`, or a name Postgres would reject), returns the full list.
  `GET /connections/{id}/namespaces` serves destinations too, and `/catalog/connectors` publishes a destination's `namespace` (with `creatable`) and `target_schema`.
  Listing and creating a destination's namespaces connect through `connect_for_namespaces`, not `connect`: `PostgresDestination.connect` refuses a schema holding DataRoute's own tables, and on a control-plane destination with no schema configured the default is `public`, so `connect` would refuse the very step that picks another schema.
  The namespace-only instance has no schema (`_schema is None`), so every write method raises "namespace operations only"; it fails closed, and `check_endpoint` and the control-plane opt-in still apply.
  `GET /connections/{id}/targets` (destination only) lists what the connection's pipelines write, as `{namespace, table, pipeline: {id, name}}` from `effective_target`, so the wizard never re-derives that rule.
  **A destination says how long its names may be** (`BaseDestination.max_name_bytes`, `PostgresDestination` 63, published as `max_name_bytes` in `/catalog/connectors`; None = unchecked): `validation.check_name_lengths` counts UTF-8 bytes of the effective namespace and table, because Postgres cuts an identifier at 63 bytes silently and two long names sharing their first 63 would land in one table.
  The API enforces it on create and `/pipelines/validate` (400, with "name the destination table" when the table is just the source's name), so a SQL Server source table of up to 128 characters needs an explicit shorter destination name on Postgres; the source side has no limit beyond the `stream` column's 255.
  It is **not** enforced at run time: a pipeline made before this may already have a name Postgres truncated, and failing its runs would leave it stuck, since its target is not editable. The wizard counts the same bytes (`lib/bytes.ts`), says so under the field, refuses to create a too-long schema and blocks Next with the reason.
  **Two pipelines cannot write the same place**: create and `/pipelines/validate` answer 409 (invalid) naming the pipeline already writing the effective `(namespace, table)` on that destination connection, so a pipeline with no `target_config` is compared by what it actually writes; the same table name in another namespace, or another table in the same one, is fine.
  Pipelines that already collide keep working (they are only checked on create), and there is no database constraint — an existing duplicate would fail the migration and the check is racy like the other friendly ones.
  `target_config` is not updatable (it is absent from `PipelineUpdate`, like `stream`); `/pipelines/validate` also connects to the destination to check its namespace exists.
  Delete drops the effective table in the effective namespace (`_connected_destination(..., namespace=)`), and `_assert_table_not_shared` compares effective targets, so a stream name shared with a pipeline writing elsewhere no longer blocks it.
- **Source contract:** `connect(config)`, `discover(stream) -> SourceSchema` (takes the stream — a source has many tables), `extract(stream, state) -> Iterator[Record]`, `close()`.
  Optional: `replica_identity_columns(stream) -> set[str] | None` (CDC only, see below), `extracted_full_snapshot() -> bool`, `list_streams() -> list[str]` (enumerate tables/views in the connection's schema for the UI table picker; default `[]`; Postgres & Azure SQL implement it via `information_schema.tables`), `list_namespaces() -> list[str]` (the choices for the namespace above; default `[]`; Postgres reads `pg_namespace` for schemas the user has USAGE on, Azure SQL `sys.schemas`, both without system schemas).
- **Destination contract:** `prepare_staging_table(staging_table, stream, schema, primary_key_columns)`, `write_staging`, `merge_to_final` (snapshot), `apply_changes(..., full_snapshot=False)` (CDC), `cleanup_stale_staging_tables`, `close()`.
- **Capability declaration:** sources set `supported_strategies`; destinations set `supported_write_modes` and `supported_delete_strategies`.
  `connectors/validation.py:validate_capabilities` enforces the pipeline config against these (and the matrix above) pre-flight, raising `PipelineConfigError`.
  **A non-empty `primary_key_columns` is required for every pipeline** (all read/write modes) — the PK is the dedup key.
  A column listed twice is rejected too (review L-15).
  `validation.py:validate_source_primary_key` is a **second, source-aware** check the executor runs *after* `connect()`/`discover()` (it needs the live source) and *before* `prepare_staging_table` — still pre-flight (no tables/data yet): it verifies every PK column exists in the discovered schema, then calls `BaseSource.has_unique_key(stream, cols)` (default `None`; `PostgresSource` queries `pg_index` for a **valid** (`indisvalid AND indisready` — a failed `CREATE UNIQUE INDEX CONCURRENTLY` leaves an INVALID index over duplicates), non-partial, non-expression unique index whose **key** columns (the first `indnkeyatts` — INCLUDE columns don't count) are a **subset** of the PK; `AzureSqlSource` likewise requires an enabled (`is_disabled = 0`), non-filtered unique index, excludes `is_included_column`, and resolves the table with `OBJECT_ID(QUOTENAME(schema) + '.' + QUOTENAME(table))` — review M-09).
  When uniqueness is verified (`True`) the PK columns must also be **NOT NULL** in the discovered schema: a unique index over nullable columns admits any number of NULLs and the final table's PK can't store NULL — previously a FAILED/retry loop on NotNullViolation (review H-09).
  Not checked when uniqueness is unknown (`None`): views report every column nullable.
  `False` (base table with no covering unique key) → `PipelineConfigError`/`CONFIG_ERROR` — otherwise dedup-on-PK would silently collapse distinct rows on FULL_LOAD.
  `None` (view/matview/foreign table/missing — can't structurally verify) → trust the config and proceed.
  This is the one config check that runs after `connect()` by necessity.
  For **CDC** pipelines it also requires the PK to be covered by the table's **replica identity** (`BaseSource.replica_identity_columns(stream)`, default `None` = unknown; `PostgresSource` reads `relreplident`: default → PK columns (empty without a PK), USING INDEX → that index, FULL → all columns, NOTHING → empty): a DELETE event carries only those columns, so a PK outside them staged deletes that matched no row and were dropped silently (review H-03) → `PipelineConfigError`/`CONFIG_ERROR`.
  An **empty discovered schema** (a missing/typo'd source `stream`) is caught right after `discover()` → `CONFIG_ERROR` (`"not found"`), instead of the confusing "PK columns do not exist." `validation.py:validate_connector_config` validates the **resolved** connector config against the connector's declared `config_schema` (JSON Schema, via the `jsonschema` lib) right before `connect()` — a bad/missing key is terminal `CONFIG_ERROR`, not a retryable connect failure.
  A connector with no/empty `config_schema` (or a mock) is skipped (`isinstance(schema, dict)` guard).
  Every connector's `config_schema` sets **`additionalProperties: false`**, an `sslmode` enum (libpq's six values) and a `port` range 1–65535: a misspelled `ssl_mode` used to be accepted and silently drop the TLS requirement (review M-21).
  Consequence: a stored config with an undeclared key now fails validation (CONFIG_ERROR at run start).
- **Everything dedups on the business primary key.** The **final table** holds business columns + one curated metadata column `_extracted_at timestamptz` (see below) and a unique constraint on `primary_key_columns`.
  No `_dr_`-prefixed columns reach the final table.
  Every write uses composite `ON CONFLICT (pk_cols)`: MERGE/CDC `DO UPDATE` (upsert), APPEND/REPLACE `DO NOTHING` (insert-or-skip).
  So **reprocessing the same key — a retry, a `>=` incremental boundary, a reset watermark — never produces a duplicate row, in any mode.**
  This means DataRoute can write to **pre-existing** target tables: on reconcile, `_has_unique_on` looks for a unique index `ON CONFLICT (pk)` can actually infer — valid, non-partial, no expressions, key columns (first `indnkeyatts`, so INCLUDE columns don't count) exactly the PK — and creates `<table>_dr_uk` if there is none.
  That name is built by `_unique_index_name` (hashed and shortened past Postgres's 63 bytes, where it used to become the table's own name) and freed first by `_free_index_name`: an index left under it by an earlier primary key is dropped (it would fail every retry with "relation already exists", and keep enforcing the old key), while any other relation holding the name is a `CONFIG_ERROR`.
  A partial or mixed-expression index used to pass, nothing was created, and every merge failed (review M-08).
  The **staging** table is `_dr_`-instrumented: business columns + `_dr_extracted_at`, `_dr_operation`, `_dr_absent text[]`, and an identity `_dr_seq` (used to collapse to the latest row per PK — `DISTINCT ON (pk) ORDER BY pk, _dr_seq DESC`, shared by `merge_to_final` and `apply_changes`, so in-batch duplicate keys dedup with most-recent-wins).
  `_dr_absent` lists the columns an event did **not** carry (key missing from `Record.data` — distinct from an explicit `None`); NULL for complete rows (every snapshot/FULL_LOAD row). wal2json omits **unchanged TOASTed values** from an UPDATE, so `apply_changes` gives every column some non-DELETE event omitted the newest value any event in the batch *sent* for that key (`first_value … ORDER BY sent DESC, _dr_seq DESC`), falling back to the final table's current value (LEFT JOIN) when none did — collapsing to the latest row alone wrote NULL over large columns on every unrelated UPDATE (review C-05).
  Those per-column windows are built only for columns that actually appear in `_dr_absent`, so complete batches (bootstraps) cost what they did.
  A column is "data" iff it does NOT start with `_dr_`.
  Staging table name = `staging_table_name(pipeline_id)` = `_dr_staging_<hex-no-dashes>`.
  There is no content-hash skip-unchanged — MERGE always updates on conflict (`records_skipped` counts collapsed in-batch dups).
  **A write says what it inserted, updated and deleted** (`WriteResult.records_inserted/updated/deleted`, `None` when a destination can't tell, which a test fake's plain `WriteResult(...)` still is; the executor copies them to the run on success, migration `0015`, NULL on every older run).
  `PostgresDestination._upsert_counted` wraps the upsert in `WITH w AS (… RETURNING (xmax = 0) AS inserted)` and counts in the server, so no row comes back: a row the upsert inserted has `xmax = 0`, one it updated carries the transaction's id (a Postgres implementation detail, pinned by the count tests in `test_postgres_destination.py`).
  **Updated means rewritten, not changed**: MERGE rewrites every existing key (it refreshes `_extracted_at`), so a full-load MERGE counts nearly the whole table as updated every run; counting real changes would mean skipping unchanged rows, which stops refreshing `_extracted_at` (decided against, 2026-10-23).
  Deleted is the row count of HARD_DELETE's delete, SOFT_DELETE's newly marked rows (the `IS NULL` guard keeps a marked row from counting twice), CDC DELETE events applied, and what a `REPLACE` or a CDC `TRUNCATE` emptied (`_truncate_counted`: TRUNCATE reports no count, so it costs one `count(*)` scan of the final table first).
  `write_staging` bulk-loads via **`COPY ... FROM STDIN`** (text format, NULL `\N`) — not `INSERT`/`execute_values` — streaming rows lazily through `_CopyLineReader` (a `read(size)` adapter over a line generator), not a whole-batch buffer.
  Because COPY ships text (no psycopg2 value adapters), `_copy_field` hand-serializes each value: `bytes`→`\x<hex>`, **`connectors.base.JsonText` (already-serialized JSON) → verbatim**, `connectors.base.ServerText` (a value Python can't hold, as the source's own text) → verbatim like any `str`, `dict`/json-column `list`→`json.dumps`, array-column `list`→Postgres `{…}` literal (elements serialized via `_array_element_text`: `bytes`→`\x<hex>`, datetime/date/time→isoformat, else `str`, then array-quoted), datetimes→isoformat, then one text-format field escape (`\`,`\t`,`\n`,`\r`).
  A Python `list` is ambiguous (array vs json), so `write_staging` reads each column's `information_schema.data_type` to classify it `array`/`json`/`scalar` before serializing.
  `""` (empty string) ≠ `NULL` is preserved.
  **U+0000 is dropped** (`_escape`, and `_without_nul` for json): Postgres text/jsonb can't hold it, COPY aborted the whole load on it and every retry hit the same row (an Azure SQL string can contain one).
  It is lossy: a primary key differing only by NULs collapses to one row.
- **Schema mirroring** (`prepare_staging_table` reconciles the final table each run): create with `PRIMARY KEY (pk_cols)` if absent; on an existing table, add missing columns and **widen** compatible type changes (`smallint→int→bigint→numeric`, an integer into a *bounded* `numeric(p,s)` only if `p-s` holds its digits — 5/10/19 for smallint/int/bigint, else a bigint source into `numeric(10,2)` was "already wider" and overflowed on every retry — `varchar(n)→varchar(m≥n)→text`, `numeric` precision/scale ↑, `real→double precision`, `timestamp(p)`/`time(p)` fractional-second precision ↑ within the same type and time-zone-ness — review M-14); an `ALTER` into `character(n)` is never taken from a non-char column (it space-pads every existing value; the source then ends as a `CONFIG_ERROR`, though a destination that is *already* `char(n)` is kept); an incompatible/narrowing change raises `PipelineConfigError` (terminal `CONFIG_ERROR`, manual intervention); columns are never dropped.
  `discover` returns full DDL types **and nullability** via a single `pg_attribute` query (`format_type(atttypid, atttypmod)` + `attnotnull`), so length/precision/arrays are preserved (`varchar(10)`, `numeric(10,2)`, `integer[]` — *not* coarse `information_schema` types); `SourceSchema.not_null` carries the NOT-NULL column set. `SourceSchema.primary_key` carries the source's own key, in key order.
  Non-built-in types (enum/domain/custom) are created as `text`.
  Both source `discover` and the destination's `_final_columns` use `format_type`, so widening compares like-for-like.
- **NOT-NULL mirroring** (final table only — **staging is always nullable**, since CDC DELETE rows stage PK-only): on create, emit `NOT NULL` for `not_null` columns; on reconcile, an **added** column is always nullable (existing rows have no value); a column the source **tightens** (nullable→NOT NULL) gets `SET NOT NULL` after a `WHERE col IS NULL LIMIT 1` pre-check (existing NULLs → `PipelineConfigError`/`CONFIG_ERROR`); a column the source **loosens** gets `DROP NOT NULL`.
  PK columns are skipped (nullability owned by the key).
  A final column the source **no longer has** (columns are never dropped) gets `DROP NOT NULL` too, curated and PK columns excepted — otherwise every insert failed on it forever (review M-13).
  Defaults and CHECK constraints are intentionally **not** mirrored (defaults are useless in a sink and `now()`/`nextval` would mislead).
- **Curated `_extracted_at`** (final table, always-on): every final table carries `_extracted_at timestamptz`, the UTC time DataRoute read the row, sourced from staging's `_dr_extracted_at`.
  It is **not** `_dr_`-prefixed — it's exposed to downstream consumers — so a **source column named `_extracted_at` is rejected** (`PipelineConfigError`, checked at the top of `prepare_staging_table`).
  So is any source column starting with **`_dr_`** (same check): a column is "data" iff it doesn't, so such a column was created but never populated or merged, and `_dr_seq`/`_dr_operation`/`_dr_absent` failed staging creation with a duplicate-column error.
  `merge_to_final`/`apply_changes` insert it alongside business columns; **MERGE/CDC refresh it on upsert** (`_extracted_at = EXCLUDED._extracted_at`, so MERGE now always `DO UPDATE` even for an all-PK table), **APPEND/REPLACE keep the first write's value** (`DO NOTHING`).
  On a **fresh create** the column is `NOT NULL DEFAULT now()` (DataRoute's writes always supply it explicitly, so the default only backstops non-DataRoute inserts); **pre-existing** final tables get it added **nullable** (historical rows have no value — same as the added-column policy).
  There are **two** curated metadata columns in the final table — this and `_deleted_at` — and everything else there is business data.
- **Curated `_deleted_at`** (final table, always-on): `_deleted_at timestamptz`, NULL = live, a timestamp = the row was absent from a snapshot.
  Same rules as `_extracted_at` — not `_dr_`-prefixed, so a **source column named `_deleted_at` is rejected** by the same loop at the top of `prepare_staging_table`, and it's added **nullable** to pre-existing tables.
  Unlike `_extracted_at` it is **never `NOT NULL` and has no default**, because NULL is what marks a row live.
  It's added to **every** final table, not just SOFT_DELETE pipelines: `prepare_staging_table` doesn't receive the delete strategy and threading it through would change an `@abstractmethod` signature, breaking every destination and test fake.
  Only `merge_to_final` under `SOFT_DELETE` ever writes it; the staging table never carries it (deletion is inferred from *absence*, and `_data_columns` filters on the `_dr_` prefix so the insert column list is unaffected).
- **Connection endpoints are guarded** (`connectors/endpoints.py:check_endpoint`, called first in every connector's `connect()`): the host is resolved and refused (`PipelineConfigError` → CONFIG_ERROR / API `ok:false`/400) if any address is **link-local** (cloud metadata) or equals the **control-plane DB server** (address + port of `DATAROUTE_DB_URL`) — any member could otherwise point a connection at DataRoute's own database and stream `secrets`/`users` out (review H-14).
  Private ranges and loopback stay allowed: reaching internal databases is the product's job.
  Matched by resolved address, not spelling; DNS rebinding between this check and the driver's own lookup is a known gap.
  **Opt-in for destinations:** `DATAROUTE_ALLOW_CONTROL_PLANE_DESTINATION=true` (`Settings.allow_control_plane_destination`, default false) lets *destination* connections use the control-plane server — self-hosters may want results beside DataRoute's tables.
  It is deployment-wide and environment-only (the API and the worker both enforce the guard, so it must be set for both; there is no API or UI to change it).
  Sources stay refused regardless (`check_endpoint(..., destination=False)`): reading is how `secrets`/`users` would leave.
  An allowed destination gets `True` back and `PostgresDestination.connect` then refuses the schema holding DataRoute's own tables (wherever `alembic_version` is) — otherwise schema `public` + stream `users` under REPLACE truncates DataRoute's users, and MERGE overwrites `secrets` or `pipeline_runs`.
  Every connect is bounded by `CONNECT_TIMEOUT_SECONDS` (psycopg2 `connect_timeout`, pyodbc `timeout`) — a blackholed host used to hang an API thread indefinitely.
- **Secrets:** `kv:<key>` values in a connector's **`x-secret` fields only** are resolved (via `dataroute/secrets.py` `resolve_config(config, resolver, config_schema=, tenant_id=)`) **before** `connect()`; a `kv:` string in any other field is an inert literal.
  That restriction is the security boundary: a ref resolved into `host`/`user` comes back as plaintext in driver errors (`could not translate host name "<secret>"`), which `/test`, `/streams` and `run.error_message` return — it made every field a decryption oracle.
  Connectors receive plain values; resolved config is never persisted.
  A missing secret → `PipelineConfigError` → `CONFIG_ERROR`.
  Resolvers take `resolve(key, tenant_id)`.
  `EnvSecretResolver` maps `kv:<key>` → `DATAROUTE_SECRET_<KEY uppercased, non-alnum→_>` env var (deployment-wide, ignores tenant) and **refuses `DATAROUTE_SECRET_KEY`**, which is also `Settings.secret_key` (`kv:key` would otherwise hand out the Fernet master key).
  `DbSecretResolver` maps `kv:<secret-id-hex>` → the encrypted `secrets` table (Fernet, key from `Settings.secret_key`) and is **tenant-scoped**: another tenant's secret is reported exactly like a missing one.
  A ciphertext the current key can't decrypt (the key was changed) raises `UndecryptableSecretError` (a `PipelineConfigError` → CONFIG_ERROR, not a retried FAILED), and `ChainedSecretResolver` re-raises it instead of falling through to env, whose "not set" would hide the cause (review L-05).
  The API never accepts a client-chosen ref: `_store_secrets` (`api/connections.py`) 400s a `kv:` value in an `x-secret` field unless it is that connection's own unchanged stored ref (which is how the SPA keeps a secret the user left blank), **and only while every declared non-secret field is unchanged** (unset/null/"" compare equal; undeclared keys ignored).
  Changing any setting — host, port, user, sslmode, driver, even schema — requires re-entering every stored secret, or anyone who can edit a connection repoints it and receives the password on the next `/test` or run.
  `ConnectionForm.tsx` mirrors this: once a setting differs from the loaded value, stored secrets become required inputs.
  Secrets are sent exactly as typed (only they were trimmed before, so a password with a leading or trailing space was stored as a different one); a whitespace-only value still counts as not entered.
  On PATCH an **omitted** `x-secret` field keeps the stored ref (merged in before `_store_secrets`, so the same re-entry rule applies); PATCH used to behave like PUT and drop it (review L-09).
  Send `""` to clear one.
  A secret that **leaves** a connection — its password replaced, or the connection deleted — is deleted from `secrets` in the same transaction (`_drop_unreferenced_secrets`), unless another connection of the tenant still references it (rows from before refs were tied to one connection may share one) (review M-07).
  The `secrets` table + `DbSecretResolver` are the v1 slice of the engine-wide secret store, added for the API (users entering credentials); the worker resolves them too (see **Secret resolution is end-to-end** below).

**Records & operations:** `Record.operation: Operation | None` (`enums.Operation` = INSERT/UPDATE/DELETE/TRUNCATE).
`None` for snapshot strategies; set per event by a CDC source.
DELETE events carry the table's **replica identity** columns in `data`, not necessarily the pipeline PK — which is why CDC requires the PK to be covered by the replica identity (see `replica_identity_columns`).

**CDC (`read_strategy == CDC`):** `PostgresSource` reads logical replication via the **`wal2json`** plugin (format-version 2; one JSON change object per message → native-typed `Record.data`, no text parsing).
It passes **`numeric-data-types-as-string`** (needs wal2json ≥ 2.3): as bare JSON numbers `json.loads` made numerics floats (numeric(38,10) lost digits — review H-01), and wal2json emits NaN/±Infinity as `null` because JSON can't represent them.
`_change_value` converts back by wal2json's per-column `type`: smallint/integer/bigint/oid → `int`, real/double precision/numeric → `Decimal` (exact; NaN/Infinity included), json/jsonb → `JsonText`.
`start_replication` passes `add-tables=<schema>.<table>` (each part backslash-escaped by `_wal2json_name` — space, `'`, `,`, `.`, `*`, `\` — or wal2json rejected the option on every run; review M-16) so wal2json **filters server-side** (only the configured table's WAL is decoded, not the whole DB's); `_parse_change` still filters by schema/table as a correctness backstop.
The plugin must be installed on the source DB; tests build a `postgres:16 + postgresql-16-wal2json` image (`engine/tests/wal2json/Dockerfile`).
One replication slot per pipeline, `dr_slot_<pipeline.id.hex>`, created if missing.
**Opportunistic cleanup:** every run calls `source.cleanup_stale_slots(<hexes of existing CDC pipelines>)` (default no-op; `PostgresSource` drops **inactive** `dr_slot_*` slots whose hex is no longer an existing CDC pipeline — so a deleted or no-longer-CDC pipeline's slot is reclaimed, but a paused-but-existing CDC pipeline keeps its slot).
The API's pipeline delete calls it too (`api/pipelines.py:_cleanup_slots`), and **both pass every tenant's CDC pipelines**: slots live per source database, which tenants can share, and the API once passed a tenant-scoped list and dropped other tenants' slots between their runs (review H-05).
Like staging cleanup, this only runs when *some* pipeline runs against that source DB — if the last CDC pipeline on a DB is deleted, its slot needs a manual `pg_drop_replication_slot`.
Batch **drain-and-stop**: after the optional bootstrap snapshot the run writes a non-transactional logical message (`pg_logical_emit_message(false, 'dataroute', '<slot>:<nonce>')` — callable by a non-superuser `REPLICATION` role, passed through wal2json's `add-tables` filter as `"action":"M"`) and streams until it reads that marker back: a non-transactional message is decoded where it sits in the WAL, so its arrival means every transaction committed before it has been delivered.
The checkpoint is the highest position **actually received** (message `data_start` or keepalive `wal_end`) — any of those is a safe resume point because changes arrive in commit order.
Never checkpoint a position read up front (`pg_current_wal_lsn()`) and never stop on an idle timeout: decoding a large transaction on another table emits nothing for seconds, and the old 1s idle cutoff + `upto` checkpoint skipped everything behind it permanently.
`_CDC_DRAIN_TIMEOUT` (900s) only bounds a stalled decode; a timed-out run checkpoints what it received and the next run resumes there.
Checkpoint is the LSN, carried via `BaseSource.checkpoint()` (default `None`; CDC source returns `{"lsn": int}`) → executor persists to `checkpoint_data` on success → fed back at next run start (`send_feedback` + `start_replication` from it).
The executor builds the CDC extract `state` (`{"slot", "lsn", "table"}`) and passes the slot name (it knows the pipeline id; the source does not).
Empty runs still advance the LSN so WAL is released.
`write_staging` uses `r.data.get(col)` — CDC DELETE events carry only the PK, so other columns stage as NULL.
**TRUNCATE:** wal2json's `"action":"T"` becomes a keyless `Operation.TRUNCATE` record.
Under **HARD_DELETE** `apply_changes` truncates the final table and applies only the events after the batch's *last* TRUNCATE (same transaction); under **IGNORE** it is skipped like any delete.
TRUNCATE rows never take part in key collapsing or omitted-column detection (review H-04).
**Key-changing UPDATEs:** wal2json puts the old replica-identity values in `"identity"` when the key changed (and on every UPDATE under `REPLICA IDENTITY FULL`).
`_parse_change` emits a DELETE for that old key, in stream order, before the UPDATE whenever it differs from the new row — otherwise the old key's row stayed in the final table (review H-02).
Under FULL with an unchanged key that stages DELETE + UPDATE of one key, which collapses to the UPDATE (and the DELETE's full old row even supplies TOAST values the UPDATE omitted).
Under IGNORE the old key's row is kept, like any delete.
Known limit: a key *swap* inside one transaction (needs a DEFERRABLE unique constraint) can't be told apart from a chained move without row identity, and the swapped-into key is deleted.
**Unchanged TOASTed columns on a key-changing UPDATE:** the destination recovers an omitted column from the final row at the *same* key, and a key change moves the row, so there was none and the column was written NULL (run SUCCEEDED).
`PostgresSource._fill_unchanged_columns` fills them at parse time: any column the UPDATE omitted is unchanged, so under REPLICA IDENTITY FULL the old row in `identity` supplies it, and under the default identity (old key only) a key change reads the row from the source by its new key.
**Known limit:** that read is the source's *current* row, not as-of the LSN; a later change to the column arrives as its own event and wins, so state converges, but a row already deleted at the source is not found and the column stays NULL.
**Values psycopg2 would corrupt travel as `ServerText`** on the snapshot/FULL_LOAD path: `PostgresSource.connect` registers lossless typecasters (`_register_lossless_types`) — `interval` (and arrays) always come back as the server's text (`timedelta` has no months: `'1 mon'` became `'30 days'`), and date/timestamp/timestamptz (and arrays) parse normally except `±infinity` and BC values (`infinity` became `9999-12-31…`, a BC date raised `ValueError` every run — review M-15; a year past 9999 raised the same, so `_keep_unrepresentable` keeps the server's text whenever the base caster raises `ValueError`).
The executor never lets a `ServerText` become an incremental watermark (an infinite cursor would freeze it past every later row; those rows are just re-read).
**json/jsonb values travel as `JsonText`** (a `str` subclass in `connectors/base.py`) on both paths: `PostgresSource.connect` registers psycopg2's json/jsonb typecasters with `loads=JsonText`, and `_parse_change` wraps wal2json's json/jsonb values (it renders them as a JSON string holding the document) using the per-column `type`.
The destination writes `JsonText` verbatim.
Never decode and re-encode: decoding turns JSON numbers into floats, and `json.dumps` of the str wal2json sends nested the document in a JSON string — CDC rows held `"{\"a\": 1}"` (`jsonb_typeof = string`) while snapshot rows held objects (review C-06).
A plain Python `dict`/`list` (other sources) still goes through `json.dumps`.
CDC needs `wal_level=logical` on the source DB, and on servers with **`output_plugin_libraries`** (added in Postgres 16.15; default `pgoutput, test_decoding`) `wal2json` must be in that list, or creating the slot fails with `library "wal2json" may not be used as an output plugin` — a source-DBA prerequisite (the run currently ends FAILED with that message, not CONFIG_ERROR).
The CDC test image is pinned to `postgres:16.15` and started with the setting; older servers reject it as unknown.
**Initial-snapshot bootstrap:** the first CDC run for a pipeline (detected by `state["lsn"] is None` — no prior checkpoint) snapshots the pre-existing rows (`SELECT *`, tagged `operation=INSERT`) *before* streaming, so a new CDC pipeline is self-sufficient (no separate FULL_LOAD seed needed).
The snapshot is taken after slot creation (as-of ≥ the slot's consistent point) and streaming replays from the consistent point, so the overlap window is applied twice but is **idempotent on the PK** (the same dedup guarantee as everywhere).
A run snapshots whenever the slot **cannot replay from the checkpoint**: `lsn is None` (first run, or a bootstrap that failed before applying — it re-snapshots on retry; correctness over efficiency), **or the slot is missing** (failover, invalidation-then-drop, a manual drop, DataRoute's own `cleanup_stale_slots` after a CDC → FULL_LOAD → CDC edit, or H-05's API slot cleanup), **or the slot's `confirmed_flush_lsn` is past the checkpoint** (it has discarded what lies between).
Never key this on `lsn is None` alone: a recreated slot starts at "now", and streaming from it with an old checkpoint silently skips the gap (review C-04).
The source reports it via `BaseSource.extracted_full_snapshot()` (default `False`), and the executor passes it to `apply_changes(..., full_snapshot=)`: under **HARD_DELETE** a full-snapshot run also deletes final rows whose key is absent from staging (`_delete_absent_from_staging`, shared with FULL_LOAD's snapshot delete-detection), because a snapshot only upserts and no DELETE event survives a gap.
Rows deleted *after* the snapshot still arrive as DELETE events, so they are in staging and handled by the event path.
This also applies to the very first bootstrap onto a pre-existing final table: stray keys not in the source are deleted, as FULL_LOAD + HARD_DELETE would.
Snapshot rows stage first (lower `_dr_seq`) so streamed changes win the collapse.

**Incremental (`read_strategy == INCREMENTAL`):** cursor column lives in `Pipeline.read_config` JSON (`{"cursor_column": ...}`), symmetric with `schedule_config`.
The executor loads the prior high-water mark from the last successful run's `checkpoint_data`, passes it to `extract` as `state`, and persists the new max (`{"cursor_column", "cursor_value"}`) on success only.
Boundary operator is derived from `write_mode`: `>=` for MERGE/REPLACE (idempotent re-read), `>` for APPEND.
Both sources read `WHERE (c <op> :watermark OR c IS NULL)`: a NULL cursor never compares past a watermark, so those rows were never synced after the first run (review M-12); re-reading them every run is harmless because writes dedup on the PK.
Cursor values serialize to JSON as strings that round-trip (`_serialize_cursor`: date/time/datetime → isoformat, Decimal/UUID → `str`, `bytes` → `\x<hex>`); the source binds the stored string back as a text parameter and Postgres compares it against the column's own type.
`AzureSqlSource` converts a watermark for a naive `datetime`/`datetime2`/`smalldatetime` cursor back to a `datetime` before binding (`_cursor_param`): as a string, `datetime` rejects the six fractional digits and every run after the first failed (review M-11).
`datetimeoffset` stays a string — pyodbc drops tzinfo when binding a `datetime`.
The watermark is built and `json.dumps`-checked **before** the merge: an unserializable cursor type (e.g. a Postgres `bytea` cursor, which psycopg2 returns as `memoryview`) is `CONFIG_ERROR` with nothing written (review H-06).
**Known limits of cursor reads** (inherent, not bugs — review L-16): a row is only seen if it is **committed** when the read runs and its cursor is past the watermark.
So (1) a transaction that commits *after* a run, with a cursor value **below** the watermark that run recorded (a long transaction, or a cursor set by the app rather than at commit, e.g. `updated_at = now()` taken at transaction start), is skipped forever, in every write mode; (2) under APPEND's `>`, a row that shares the watermark's exact value but commits after the read is also skipped forever (MERGE/REPLACE's `>=` re-reads ties).
There is no look-back window.
A pipeline that can't tolerate this should use a monotonic commit-time cursor, FULL_LOAD, or CDC.

**Restart from…** (2026-10-24, migration `0021`, `api/restarts.py`): `Pipeline.restart_from` (JSON) holds a pending restart and `restart_id` (UUID) names it; INCREMENTAL and CDC only (FULL_LOAD is 400, it has nothing to resume).
`{"from": "start"}` makes the next run read as if it had no checkpoint (INCREMENTAL: no watermark; CDC: `lsn` None, so the source re-snapshots, and under HARD_DELETE deletes absent keys); `{"from": "run", "cursor_column", "cursor_value", "run_id", "completed_at"}` (INCREMENTAL only) copies a past successful run's watermark in, so purging that run changes nothing.
The executor reads it in `_build_extract_state` in place of `_load_checkpoint`; a run restart whose `cursor_column` is no longer the pipeline's is `CONFIG_ERROR`, and so is a `from: run` on CDC; `update_pipeline` refuses (409) a change of read strategy or cursor column while a `from: run` restart is pending, so both are reachable only by editing the row (a `from: start` restart survives any edit: FULL_LOAD ignores it and its success clears it).
It stays until a run **succeeds**: the clear is in the same transaction as SUCCEEDED, guarded on the `restart_id` the run read, so a restart set or replaced mid-run (a new `restart_id` every PUT) survives; a FAILED run keeps it and its retry reads from the same place.
`restart_from` is `sa.JSON(none_as_null=True)`: a plain `sa.JSON` stores `None` as JSON `null`, which IS NOT NULL (the trap under `checkpoint_data`), and the cleared restart then still read as set to SQL.
`GET /pipelines/{id}/restart-points` (the 20 latest successful runs whose watermark is on the current cursor), `PUT /pipelines/{id}/restart` (`{from, run_id?}`, 409 while a run is active, under the pipeline row lock like `set_status`) and `DELETE /pipelines/{id}/restart` (404 when none) all need `pipelines:update` (it changes what the next run writes, like an edit); audited as `pipeline.restart` (`from` and `run_id`, never the watermark) and `pipeline.restart_cancel`. `PipelineOut.restart` shows it.
The SPA's `components/RestartPipeline.tsx`: `RestartButton` (pipeline detail's head, a dialog with the two choices, a run picker and a Run now switch for `pipelines:operate`; portalled to `body`, since inside `.page-head` its Select took the head's button style) and `RestartNotice` (top of the detail card, `lib/restart.ts:restartText`, with Cancel restart).
Not built: emptying the destination first, rewinding CDC to an earlier LSN (the slot has discarded it), a typed watermark.

**Concurrency model:**
- Worker claim: `_try_claim_next_run` selects QUEUED candidates; `_attempt_claim` runs a **status-guarded** `UPDATE pipeline_runs SET status=CLAIMED WHERE id=:id AND status=QUEUED` and treats `rowcount != 1` as "lost the claim" (rollback, try next) — this is the real gate and prevents re-claiming a terminal run whose `RunClaim` row was already deleted.
  It then inserts `RunClaim(run_id PK)` (cross-worker gate; `IntegrityError` → rollback/skip) and commits.
  Each attempt is its own transaction.
  (Savepoints via `session.begin_nested()` are used by the scheduler's `_try_insert_run`, not here.) The claim also sets a fresh **`pipeline_runs.claim_token`** (uuid4, migration `0007`).
- **Claim fencing:** every executor write to its run — each status transition, `error_message`, `checkpoint_data` — is `UPDATE … WHERE id=:id AND claim_token=:mine` (`RunExecutor._set_run`), and the claim delete is conditioned the same way (`heartbeat.owns_run`).
  `rowcount != 1` means the claim was revoked → `_ClaimLost`: the executor stops, writes **no** status and deletes **no** claim (both now belong to whoever re-claimed the run).
  Fence on the token, never `worker_id`: it defaults to the hostname, which two workers on one host share.
  Never write a run's status via ORM attribute assignment in the executor — that is an unfenced by-PK update.
- **Heartbeat:** `worker/heartbeat.py` `ClaimHeartbeat` refreshes `run_claims.claimed_at` every `Settings.worker_heartbeat_seconds` (default 30) from **its own thread and connection** for the whole of `execute()`, because a merge is one statement that can outlast the stale-claim threshold — the old per-extract-batch heartbeat let the sweeper re-queue live runs mid-merge (and mid-prepare).
  `Settings` rejects a heartbeat ≥ `stale_claim_threshold_seconds`.
  A beat that matches no row sets `lost`, which the extract loop checks between batches.
  Tests that construct `RunExecutor` without `heartbeat_interval_seconds` get no thread (in-memory SQLite gives a second connection an empty database); heartbeat/executor-thread tests use a file-backed SQLite engine.
- **Cancel** (`POST /runs/{id}/cancel`, `api/runs.py:cancel_run`; the SPA's `RunsTable` offers it on active runs when the page passes `onCancelled`): a guarded update to `CANCELLED` that clears `claim_token` and deletes the claim, so a worker executing the run stops at its next fenced write or heartbeat without writing.
  Best effort: a merge already in flight on the destination still commits.
  CANCELLED is terminal and never retried (review M-18).
- **Stale-claim sweep** (`SchedulerService._sweep_stale_claims`) and `startup_cleanup` both reclaim through `worker/cleanup.py:reclaim_run` (`startup_cleanup` takes only this worker's runs whose claim is older than `grace_seconds`, `2 × worker_heartbeat_seconds` from `__main__` — `worker_id` defaults to the hostname, which two worker processes on one host share, and matching on it alone re-queued the live sibling's run mid-merge; a predecessor that died inside the grace period is left to the sweep): a guarded `UPDATE … WHERE claim_token=<read> AND status IN active` (an owner that commits a terminal status between the read and write wins) that clears `claim_token` to revoke the old owner's fenced writes.
  **A reclaim counts as an attempt** (`attempt + 1`); once `attempt > max_retries` the run ends FAILED ("worker stopped responding") instead — a run that killed its worker every time (OOM) used to be re-queued forever (review M-18).
  A deploy's SIGKILL mid-run also spends an attempt.
  The sweep is isolated per claim (`_reclaim_stale_claim`, each in its own `try`/commit/rollback, logged on failure): the loop used to share one commit and sit before `_enqueue_retries` in `tick()`, so one claim whose reclaim raised aborted the sweep and skipped retries for every tenant, every tick.
  A failed claim is simply retried next tick.
- **Graceful stop** (review L-03): the worker's `ShutdownFlag` (SIGTERM/SIGINT) is passed to `RunExecutor(shutdown=)`, which checks it between extract records (a per-record flag read, like the lost-claim check — they ran only when a batch filled, so a source that trickles rows kept a stopping or revoked run going) and once more before `MERGING`.
  A stop there **hands the run back** (`_hand_back`): one fenced `UPDATE … WHERE claim_token=:mine` to `QUEUED` (clearing `claim_token`/`worker_id`, **no attempt spent** — nothing failed) plus the claim delete, in one commit; the half-loaded staging is recreated by the next run's `prepare_staging_table`.
  A merge already under way is left to finish — compose gives the worker `stop_grace_period: 2m` for that (Docker's default is 10s).
  Verified `uv run` (the image's PID 1) forwards SIGTERM.
  A source that blocks without yielding (e.g. a CDC drain waiting on its marker) is not interrupted until it yields.
  An idle worker's poll sleep is sliced (`BatchWorker._sleep_unless_stopping`, 1 s) so SIGTERM ends it promptly: one `time.sleep(poll_interval)` resumes after the handler returns (PEP 475).
- **A run uses one pipeline config** (review L-04): `execute()` replaces the loaded `Pipeline` with a column-for-column copy that is **not in the session**, so the commits of `_set_run` can't expire it and reload a newer config.
  The API's "no behaviour edit while a run is active" 409 is an unlocked check-then-commit, so an edit can still commit mid-run; before this the run re-read `read_strategy`/`delete_strategy` after each commit and could stage under FULL_LOAD and apply as CDC.
  Don't read pipeline config through the session inside `execute()`.
- **Destination staging lock:** `PostgresDestination.prepare_staging_table` takes a session-level `pg_try_advisory_lock` keyed on `<schema>.<staging_table>` before touching staging and holds it until `close()`.
  `close()` releases it explicitly (`pg_advisory_unlock_all()`, best effort, logged on failure): a session lock is otherwise dropped only when the server backend exits, asynchronously, so a run starting right after one closed could still find it held (a flaky `test_second_run_cannot_touch_staging_held_by_a_live_run`).
  Staging is per pipeline, so this is what stops a second run of the same pipeline from dropping a live run's half-loaded staging table (which the merge would then treat as the full snapshot — HARD_DELETE deleted live rows).
  Failing to get the lock is a plain `RuntimeError` → `FAILED` (retryable), raised before anything is dropped.
  `cleanup_stale_staging_tables` uses the same lock as its in-use test: it drops a stale-looking staging table only if it can take that table's lock (the active-pipeline list is read before the tables are listed, so a run claimed in between used to lose its fresh staging table — review M-27), under a 5s `lock_timeout`, and rolls its connection back on failure.
  The executor runs both cleanups (staging, slots) through `_housekeep`: a cleanup failure is logged, never the run's failure.
  **A successful run drops its own staging table** right after `SUCCEEDED` is committed (`destination.drop_staging_table`, through `_housekeep`): nothing reads it once the apply has committed, and a retry re-extracts into a new one.
  It used to stay until another pipeline's run in the same schema cleaned it up, so a pipeline alone in its schema kept a second full copy of its last load there for good (1.4 GB beside a 1.5 GB table at 5M rows).
  A FAILED, CONFIG_ERROR, cancelled or handed-back run leaves it for the next run or the stale-staging cleanup.
  `PostgresDestination.drop_staging_table` sets `lock_timeout = '5s'` like that cleanup, so a session reading the table fails the drop instead of hanging the worker (pipeline delete uses the same method, where a failure was already a warning).
- **Pipeline status transitions are explicit** (`api/pipelines.py:_TRANSITIONS`, review L-08): pause/resume only from ACTIVE or PAUSED, enable only from DISABLED or ACTIVE, disable from anything; anything else is 409.
  DISABLED is a hard stop (no schedule, no manual runs) that only `enable` lifts — `pause` on a disabled pipeline used to set PAUSED, which allows manual runs.
  The worker enforces it too: a run claimed for a DISABLED pipeline (queued before the disable) ends `CANCELLED` ("The pipeline was disabled before this run started.") before connecting to anything, instead of executing and recreating the tables a delete just dropped; a PAUSED pipeline's run still executes, as pause stops only the schedule.
- **Pipeline delete closes the door first** (`api/pipelines.py:delete_pipeline`, review M-17): it sets the pipeline DISABLED and commits *before* any destination I/O (the scheduler, retries and Run now all refuse non-ACTIVE, so nothing new can be queued), checks for active runs, drops the final table (fatal on failure) and staging table (warning), then **re-checks** for a run that started meanwhile before deleting rows.
  Any abort restores the original status.
  The last checks (still DISABLED, no active run) run in `_lock_and_recheck` under `SELECT … FOR UPDATE` on the pipeline row, in the same transaction as `_delete_rows`, whose commit releases it; `set_status` and `trigger_run` take the same lock, so an `enable` or Run now arriving after that point waits and then gets a 404, where the checks used to run before `dest.close()` in a transaction of their own and left a window to reopen a pipeline about to be deleted.
  The restore covers a failure in the final delete too, and uses the id read at the start (an error handler must not touch an instance another request may have deleted).
  SQLite ignores `FOR UPDATE`, so the blocking itself is proved against Postgres (`tests/connectors/test_pipeline_delete_lock.py`); the API tests pin the order of checks and that `set_status` asks for the lock.
  Before this a run started mid-delete recreated the table the user had just dropped.
- **One scheduler serves every tenant**, so it must not trust or die on per-pipeline data: the API validates `schedule_config` per `schedule_type` on create and update (`api/pipelines.py:_check_schedule_config`; strict positive ints ≤ 366 days, unknown keys rejected, MANUAL must be empty; omitted keys fall back to `scheduler/evaluator.py`'s defaults), and `SchedulerService` isolates each pipeline (`_enqueue_if_due` in try/except → log + rollback) and each tick (review H-07).
- **Bounded polling** (review M-26): the worker's claim poll is served by the partial index `ix_pipeline_runs_queued` on `queued_at WHERE status = 'QUEUED'` (migration `0010`), and `SchedulerService._enqueue_retries` walks the ACTIVE pipelines and checks each one's latest run (`_latest_run`, indexed) instead of loading every FAILED run in history each tick — so per-tick work scales with pipelines, not with how long the system has run (`test_retry_scan_does_not_grow_with_run_history`).
  Each pipeline costs one indexed latest-run query per pass and nothing else: whether a run is active is read off that run (at most one is active — the unique index — and it is always the newest), where a separate `COUNT` used to double the cost (`test_the_scheduled_pass_costs_one_query_per_pipeline_plus_the_list`).
  A single window query over all runs would be fewer statements but would scan every run in history each tick, so the per-pipeline lookup stays; each pass also lists the active pipelines afresh (a constant, and the sweep between the passes can change what they should see).
- **Retries own a failed pipeline until they run out** (review L-01): while the latest run is FAILED with `attempt <= max_retries`, `_enqueue_if_due` leaves the pipeline to `_enqueue_retries` (backoff `retry_delay_seconds * 2**(attempt-1)`), counted from the failed run's `completed_at` (else `queued_at`), not from when a scheduler notices — `now + delay` made the slot differ between schedulers and added their lag to the backoff, against the L-02 rule; a slot already in the past is simply due; the normal schedule resumes with `attempt=1` once retries are exhausted.
  The scheduled pass runs first in a tick and used to pre-empt every retry.
- Scheduler dedup: partial unique index on `(pipeline_id, scheduled_for WHERE scheduled_for IS NOT NULL)`.
  Use `IntegrityError` + rollback in `_try_insert_run`, but only a *unique violation* (`_is_unique_violation`: pgcode 23505 / SQLite "UNIQUE constraint failed") is the expected lost race; any other `IntegrityError` (FK, NOT NULL) is re-raised to the per-pipeline handler — it used to be swallowed, leaving the pipeline silently unscheduled.
  It only works because `next_run_time` derives the slot from state every scheduler sees alike — never from `now` (review L-02): a first run is slotted at `pipeline.created_at` (`first_run_at`), a breached SLA keeps its computed time, and FIXED_INTERVAL anchors on the last run's `completed_at`, else its `queued_at`.
  With `now` the index never matched, so a scheduler that read "no runs yet" after another's run had already finished queued a second one (the one-active-run index can't see a finished run).
  A slot must never repeat an earlier run's, or that insert is refused on every tick.
- `Pipeline.active_run_id` — column exists, clear-sites exist, but nothing sets it in v1.
  **One active run per pipeline is enforced by the database**: partial unique index `uix_pipeline_runs_one_active` on `pipeline_runs(pipeline_id) WHERE status IN (active)` (migration `0008`; declared with both `postgresql_where` and `sqlite_where` so SQLite tests get the same partial semantics).
  The API's and scheduler's "no active run" checks only give the friendly answer — they raced each other and queued two runs (review H-11); the loser of the insert now gets `IntegrityError` → API 409 / scheduler skip.
  It also makes multiple scheduler instances safe from double-queuing.
  Migration `0008` cancelled surplus QUEUED duplicates (the first writer of `CANCELLED`).

**Two-phase execution:** QUEUED → CLAIMED → RUNNING → STAGED → MERGING → SUCCEEDED.
Terminal: SUCCEEDED, FAILED, CANCELLED, **CONFIG_ERROR**.
The worker writes all extracted records to a staging table before applying — never delete from final table during extraction phase.
For snapshot strategies the apply step is `destination.merge_to_final`; for `CDC` it is `destination.apply_changes` (the executor branches on `read_strategy`).

**Terminal status is the claim's release:** the executor deletes its claim **only after** a terminal status (SUCCEEDED/FAILED/CONFIG_ERROR) is committed.
`_finish` retries that write (`_FINISH_ATTEMPTS`, rolling back between tries so `pool_pre_ping` hands out a fresh connection); if it still can't be written the claim is left in place, the stopped heartbeat lets it go stale, and the sweep re-queues the run.
Failures while closing the connectors or releasing the claim after a run are logged at warning (they were `pass`), and `ClaimHeartbeat.stop()` joins its thread with a timeout (`_STOP_TIMEOUT_SECONDS`, then logs and abandons the daemon thread) so a beat hung on the control-plane connection can't keep the executor in its `finally`.
`BatchWorker.run` and `SchedulerService.run` catch, log and roll back per iteration, so no single run or pipeline can end either process.
Before this a failed FAILED-commit deleted the claim anyway and re-raised, leaving the run RUNNING forever (blocking the pipeline's schedule, Run now, edits and delete) and killing the worker (review H-08).

**Failure classification (executor):** raise `PipelineConfigError` (from `dataroute/errors.py`) for any pre-flight misconfiguration → run ends `CONFIG_ERROR` (**terminal, never retried** — the scheduler only retries `FAILED`).
Any other exception → `FAILED` (retryable up to `max_retries`).
Config checks (capability validation, `cursor_column` presence) must run **before** `connect()` so a bad pipeline fails without opening connections or creating staging tables.
The exceptions are the checks that inherently need the live source, all in **`validation.validate_source_stream`**: the empty-schema check, the **INCREMENTAL cursor column existing in `discover()`'s columns** (a typo'd cursor used to run a silent full load on every run and report SUCCEEDED — review M-06), `validate_source_primary_key`, and for CDC **`BaseSource.cdc_prerequisite_problems()`** (default `[]`; `PostgresSource` reports `wal_level` ≠ logical, `output_plugin_libraries` without wal2json, a user without REPLICATION — before this a missing setting failed every run and was retried).
They run after `discover()` but still before any staging table is created or data written.
The same function backs the wizard's pre-flight: `POST /pipelines/validate` with a `stream` (and `read_config`) connects to the source and runs it, so "Pre-flight passed" means what the first run would check (UX review UX-05 — it used to check only the strategy matrix, and passed a non-unique key that then ended CONFIG_ERROR).
A source it can't reach is reported as `Could not check the source: …`.
The pre-flight request is latest-wins like the other fetches whose inputs can change: after Back, a change and Next, a slower answer for the old configuration can't replace the new one's.
`prepare_staging_table` raises `PipelineConfigError` too, against the live destination: a source column named like a curated column (`_extracted_at`/`_deleted_at`), an incompatible/narrowing type change, and existing NULLs blocking a `SET NOT NULL` — so those are also post-connect `CONFIG_ERROR`s.
The API applies the same `read_config` rule on create as on update (`_check_read_config`: INCREMENTAL needs `cursor_column`) and rejects an empty `stream`.

**Delivery semantics:** at-least-once.
The destination commits on its own psycopg2 connection, separate from the control-plane session, so a crash between the destination commit and the `SUCCEEDED` commit causes a retry that re-applies. all write modes are idempotent on the primary key (MERGE/CDC upsert; APPEND/REPLACE skip existing keys via `ON CONFLICT DO NOTHING`), so a retry never produces duplicate rows.
(This is row-dedup idempotency, not transactional exactly-once — a crash can still re-apply a batch, but the PK dedup makes that harmless.)

**Strategy × write-mode × delete-strategy matrix (enforced in `validate_capabilities`):** these combinations are invalid because they assume a complete snapshot that a partial read can't provide — adding a new combo means checking this:
- `write_mode == REPLACE` requires `read_strategy == FULL_LOAD` (REPLACE truncates then loads the staged set).
- `delete_strategy == HARD_DELETE` requires `FULL_LOAD` (snapshot delete-detection: delete rows absent from staging) or `CDC` (explicit delete events). **Never `INCREMENTAL`** — it would delete every unchanged row.
- `delete_strategy == SOFT_DELETE` requires `FULL_LOAD` **and** `write_mode == MERGE`.
  Rows absent from the snapshot are marked with the curated `_deleted_at timestamptz` on the final table (NULL = live) rather than deleted, and a key that reappears has the marker cleared by the MERGE `DO UPDATE`.
  The marking `UPDATE` carries a `_deleted_at IS NULL` guard so re-runs don't bump an existing marker.
  `INCREMENTAL` is excluded for the same reason as HARD_DELETE; `REPLACE` would truncate the marker history away and `APPEND`'s `DO NOTHING` could never clear a returning row's marker; `CDC` is not implemented (`apply_changes` still raises, and the matrix makes it unreachable).
  **Downstream consumers must filter `WHERE _deleted_at IS NULL`**, and nothing purges soft-deleted rows.
  Because a delete strategy now constrains a write mode, `catalog.py` publishes a fourth constraint kind, `delete_strategy_requires_write_mode`.
- `read_strategy == CDC` requires `write_mode == MERGE`.
- **Empty-snapshot guard** (review M-20): when `merge_to_final` stages **zero** rows and the mode would remove rows (HARD_DELETE, SOFT_DELETE or REPLACE) while the final table still has live rows, it raises before touching anything → `FAILED`.
  An empty snapshot is far likelier a source problem (a revoked grant, an RLS policy, a transiently empty view) than a genuinely emptied table; retries hit the same guard, so a source that really was emptied needs the user to clear the destination table.
  Not covered: a CDC re-snapshot (`full_snapshot`) that comes back empty, since its staging mixes snapshot and streamed rows.

**Records:** `records.py` holds the `Record` dataclass only (`stream`, `data`, `extracted_at`, `operation`).
There is no row hashing — dedup is by the business primary key in SQL (`ON CONFLICT` + `DISTINCT ON`).
`record_key`/`content_hash` were removed when the destination moved to PK-based upsert; don't reintroduce per-row hashing (it crashed on `bytea`/array values and nothing read it).

**Type hints:** Use `X | None` not `Optional[X]`. Use `uuid.UUID | None` not `Optional[uuid.UUID]`.

**Comments:** Write no comments unless explaining a non-obvious invariant. No docstrings.

### Key Constraints

- No Celery, Redis, or external message brokers — DB-backed queue only.
- No `pip`, `poetry`, `virtualenv` — `uv` only.
- No cron expressions — schedule types are `SLA_DRIVEN`, `FIXED_INTERVAL`, `MANUAL`.
- SQLite-compatibility required for tests — use dialect-agnostic types in models and migrations. SQLite returns naive datetimes from `DateTime(timezone=True)` columns; normalize when comparing with `datetime.now(timezone.utc)`.
- No `batch.clear()` after `iter(batch)` — creates an empty iterator. Use `batch = []` to start a new list.
- Control-plane/unit tests use `Base.metadata.create_all(engine)` with SQLite in-memory, not Alembic. The one exception is the dedicated migration test, which runs Alembic against real Postgres on purpose.

### Testing Requirements

- Every new module must have a corresponding test file.
- Tests use SQLite in-memory fixtures defined in `engine/tests/conftest.py` (`db_engine`, `session`, `tenant`, `source_config`, `dest_config`).
  **Foreign keys are enforced** on every SQLite test connection (a `connect` listener in `tests/conftest.py`; review L-19) — SQLite ignores them otherwise, and an FK bug passed every test.
  The models declare no `relationship()`, so `add_all` doesn't order inserts by FK: add/flush parents first.
- Connector tests use concrete subclass implementations, not mocks of the ABC, and run against real Postgres via the `pg_config` testcontainers fixture (`engine/tests/connectors/conftest.py`); they skip without Docker.
  Tests that need real Postgres live under `engine/tests/connectors/` even when they exercise API code (`test_pipeline_delete_lock.py`), because the fixture is there; it drops every schema before each test, so `Base.metadata.create_all` into `public` is safe.
  SQLite ignores `SELECT … FOR UPDATE`, so anything that depends on a row lock needs such a test.
- **Test timing traps** (two flakes traced to their causes, neither was load): `Settings.worker_id` read `socket.gethostname()` in a class-body default, so it was fixed at import and a host renamed afterwards disagreed with itself (it is a `default_factory` now); and a list test waited for a column header, which exists from the first render, before asserting on a row that only exists after the data loads.
  Wait for the thing you assert on, and when asserting something is *absent* wait first for the content that would contain it, or it passes before there is anything to find.
  A slow mocked response (`mockImplementation(() => new Promise(r => setTimeout(() => r(data), 300)))`) shows such a race at once.
- **Known intermittent test:** `tests/connectors/test_postgres_cdc.py::test_cdc_drain_deadline_checkpoints_only_what_was_received` failed once (2026-10-14) with `psycopg2.DatabaseError: error with status PGRES_COPY_BOTH and no message from the libpq`, from the replication read, and has passed every run since; the cause is unknown.
  If it fails again, re-run it alone and the job before suspecting a change, then investigate properly (loop it, check load and Docker timing, check whether an earlier test's walsender still holds the slot) rather than retrying or skipping it.
- Worker/scheduler tests mock only external boundaries (connectors, time) and use the real SQLite session; when the executor calls `validate_capabilities`, mock connectors must set `supported_strategies` / `supported_write_modes` / `supported_delete_strategies` (helpers `_make_fake_source` / `_make_fake_dst`).
- A migration test (`tests/connectors/test_migrations.py`) runs `alembic upgrade head` against real Postgres and asserts **`compare_metadata(...) == []`** (types and server defaults included) — SQLite `create_all` does not exercise the migrations, and tests build their schema from the models, so the two must agree (review L-17/L-18).
  A model change without its migration now fails this test.
- All tests must pass before any commit (Docker running): `uv run pytest tests/ -q`. CI runs the same on every PR (see CI).

### Commands

```bash
# test
cd engine && uv run pytest tests/ -q
cd engine && uv run pytest tests/ -v --tb=short   # verbose

# azuresql integration tests need pyodbc + the ODBC driver, which aren't on the dev Mac
# (they pytest.skip there). Run them inside the driver-equipped worker image, with the
# Docker socket mounted so testcontainers can spawn SQL Server as a sibling. --user root:
# the image runs as an unprivileged user, and uv must create /opt/venv and use the socket. Verified
# passing against mcr.microsoft.com/mssql/server:2022-latest.
cd engine && docker build -f Dockerfile.worker -t dataroute-worker:dev .
docker run --rm --user root \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v "$PWD/engine":/app -w /app \
  -e UV_PROJECT_ENVIRONMENT=/opt/venv \
  -e TESTCONTAINERS_HOST_OVERRIDE=host.docker.internal \
  -e TESTCONTAINERS_RYUK_DISABLED=true \
  dataroute-worker:dev \
  uv run --extra azuresql pytest tests/connectors/test_azure_sql.py -v

# install dependencies
cd engine && uv sync

# add a dependency
cd engine && uv add <package>

# run entry points (requires DB)
cd engine && uv run dataroute-worker
cd engine && uv run dataroute-scheduler

# generate migration SQL (no DB needed)
cd engine && uv run alembic upgrade head --sql

# apply migrations (requires DB)
cd engine && DATAROUTE_DB_URL=postgresql://... uv run alembic upgrade head

# docker build
cd engine && docker build -f Dockerfile.worker -t dataroute-worker:dev .
cd engine && docker build -f Dockerfile.scheduler -t dataroute-scheduler:dev .
cd engine && docker build -f Dockerfile.api -t dataroute-api:dev .   # FastAPI + ODBC drivers; serves :8000

# run the API locally (needs a DB; set the env)
docker run -p 8000:8000 \
  -e DATAROUTE_DB_URL=postgresql://... \
  -e DATAROUTE_API_SESSION_SECRET=... -e DATAROUTE_SECRET_KEY=<fernet-key> \
  dataroute-api:dev
```

### CI

`.github/workflows/ci.yml` runs on every pull request and on pushes to `master`, as four jobs:
`engine` (`uv run pytest tests/` with Docker for testcontainers), `azure-sql` (builds the worker
image and runs `test_azure_sql.py` inside it, as in Commands), `images` (builds the scheduler and
API images) and `web` (lint, Prettier check, test, build, and `check-image.sh` for the production web image). Integration fixtures **skip** when Docker or the ODBC
driver is missing, which would let a broken CI setup pass green, so CI sets
`DATAROUTE_REQUIRE_DOCKER` / `DATAROUTE_REQUIRE_MSSQL` and `tests/conftest.py:unavailable` turns
those skips into failures. Use `unavailable(kind, reason)`, not `pytest.skip`, in any new
integration fixture, and pass `broken=True` when the dependency is installed but did not answer (a container that
would not start): that fails unless `DATAROUTE_ALLOW_SKIP_<kind>` is set, while something merely not installed (the
ODBC driver on a Mac) still skips. Actions are pinned (`setup-uv` publishes no floating major tag; uv is
pinned to the same version as the Dockerfiles). Nothing enforces a green run before merging:
the ruleset that would require it can't be applied on the current plan (see Branching).

### Branching

`master` is the default branch and changes land through pull requests. GitHub's own branch
protection is unavailable here — it requires Pro on a private repo — so the rule is enforced
by a tracked `pre-push` hook that refuses direct pushes to `master`/`main` and refuses to
delete them. **`core.hooksPath` is per-clone, so every clone must opt in:**

```bash
git config core.hooksPath .githooks
```

It is a guardrail, not protection: `--no-verify` bypasses it, a clone that skips the config
above is unprotected, and it cannot see anything done through the GitHub web UI.

The real ruleset is already written — `.github/rulesets/master.json`, with the reasoning in
that directory's README. It cannot be applied on the current plan (GitHub gates both classic
protection and rulesets behind Pro for private repos, returning 403), so apply it if the repo
ever goes public or onto a paid plan and treat the hook as belt-and-braces from then on.

**Merging.** One pull request per change, from a branch named for its commit type (`fix/…`, `chore/…`, `docs/…`, `feat/…`) and deleted after it merges.
Merge with a **merge commit**, not a squash: each fix is its own commit and its message explains the bug it fixes.
Merge only once all four CI jobs (`engine`, `azure-sql`, `images`, `web`) are green.

---

## API + Web UX (in progress)

Building the first external interface: a **FastAPI** service + a **React SPA** for
self-service pipeline authoring, connection management, and run monitoring. Full design:
`docs/superpowers/specs/2026-06-01-dataroute-api-and-ux-design.md`.

**Settled decisions:** mixed technical/non-technical internal users → guided wizard with
guardrails + ⓘ tooltips, but **admin/technical density** (sidebar nav, dense tables), not
dumbed-down. Sidebar IA: **Overview · Pipelines · Connections · Runs**. 3-step authoring
wizard (Route → Behavior → Schedule & review; superseded the original 6-step design per
`docs/superpowers/specs/2026-07-18-web-form-layouts-design.md`) with the strategy/mode
matrix **constraining options within steps**; invalid options are **hidden, not
disabled-with-reason** (reversed 2026-08-08 — the earlier disable-with-reason design traded
a cleaner form for discoverability, and the cleaner form won). The Behavior step's three
sections **narrow downward only**: the source gates read strategy, read strategy gates write
mode, and read strategy + write mode gate delete handling. Write mode is deliberately *not*
narrowed by delete strategy even though the server enforces that relation — two-way hiding
would let the pair conceal each other's options, stranding a user who picked `SOFT_DELETE`
with no route back to `APPEND`. The delete strategy auto-corrects instead, which is what the
auto-correct effect in `Wizard.tsx` and `PipelineEditForm.tsx` is for; both need `writeMode`
in their dependency lists for that reason.
They also depend on the destination connector, which exists only once the connector catalog has loaded (possibly after the options), or a draft restored before it arrived stayed on a mode the destination rejects; the wizard has a read-strategy effect for the same late-catalog case.
Choices tied to the route reset **in the
handlers**, not an effect: `selectSource` clears the primary key and cursor and moves the read
strategy to one the new source supports; `selectStream` clears the primary key and cursor; the
Behavior step's Next also requires a supported read strategy and PK/cursor columns that exist in
the current table (after Back + another source, the old CDC choice and PK used to stay selected
invisibly and be submitted — review H-12).
The Route step is driven by the source connector's namespace, not by any assumption about schemas: with a namespace declared and not fixed by the connection, the selector (labelled with the connector's word) comes first and no table is listed until one is chosen; a connection that fixes it shows the selector disabled on that value and lists tables at once; a source with none shows no selector.
Changing the namespace clears the table, key and cursor and reloads the tables, like `selectSource`; a restored draft waits for the connections and the catalog before listing anything, since only they say whether a namespace must be chosen first.
The wizard sends `read_config.namespace` only for a choice the connection did not make, beside `cursor_column`.
Tables that already have a pipeline are listed disabled with "Pipeline already configured: <name>" (`Select` options take `disabled` and `note`; keyboard navigation skips them).
The label and the note are separate spans, and only the label shrinks (with an ellipsis; the whole text is the tooltip): a 97-character SQL Server table name pushed the reason out of sight before.
A SQL Server source table of that length was checked end to end against a real SQL Server: listed, its schema and primary key read, the default destination name refused on Postgres with the hint to name the destination table, an explicit name accepted, and the run copied its rows.
The destination half is rendered from the destination's `target_schema` (`wizard/TargetFields.tsx`, presentational like `RouteStep`; the wizard holds the state): the schema field is a `Select` of the destination's namespaces plus "Create a <label>…" when `creatable`, locked when the connection fixes it, and the table is a text input.
Only what the user typed is state (`destNsEdit`, `destTableEdit`, empty = default); the defaults are derived in render from `x-default-from` (`source.namespace` → the source's effective namespace, `source.stream` → the stream, falling back to the destination's own default namespace), so changing the route can't leave a stale default and needs no effect; the route handlers clear the typed values.
A default table that another pipeline already writes (from `GET /connections/{id}/targets`) becomes `<source namespace>_<table>` if that is free; a typed name is only reported.
A destination namespace that is not on the destination shows "<Label> '<x>' doesn't exist on the destination" with a "Create it" button, which calls `POST /connections/{id}/namespaces`; Next is blocked with the reason until it exists, and `blocker`/`reachable` share `targetProblem()`.
The wizard sends `target_config` (`{namespace, table}`, only `{table}` when the connection fixes the namespace) with pre-flight and create, and nothing for a destination that declares no `target_schema`.
The header and the review summary both name the route as `<connection> · <namespace>.<table> → <connection> · <namespace>.<table>` (`components/RouteLabel`, and `lib/target.ts:routeEndText` for the plain-text header; the review used to say `pg-src.orders` with a dot); pipeline detail and the edit form use the same component, so the route reads one way everywhere, and the suggested pipeline name is built from the qualified source stream so same-named tables don't suggest the same name; it is derived from the current route (only what the user typed is state, `nameEdit`), so changing the source or destination before saving updates it, and a typed name is kept.
`PipelineEditForm` has the same hazard for the *saved* key and cursor: once the schema loads it deselects a key column, or clears a cursor, that the table no longer has and shows a notice, which blocks Save until a valid one is picked (they were invisible in the column list, so couldn't be unticked); if the schema can't be read it blocks nothing, so a down source doesn't stop a rename.
Column existence is `Object.hasOwn(columns, name)`, never `in`, which also matches inherited names such as `constructor`.
Auth = **app login + tenant isolation** plus **permissions**.
A route asks for what it needs, never for a role: `deps.require("pipelines:delete")` (several allowed; all must be held) replaces `require_admin`, and refuses with 403 `Missing permission: …`.
The catalog, `DESCRIPTIONS` (the role editor's text), `IMPLIES` and the two built-in roles (`UserRole.ADMIN` holds everything, `MEMBER` is view/create/update/operate pipelines plus view/use connections and view runs) live in code in `dataroute/permissions.py`; a role nobody defined holds nothing.
**Custom roles** are per-tenant rows of `roles` (migration `0014`: name unique per tenant, description, `permissions` JSON); the built-ins are never rows. `users.role` is a plain string holding `ADMIN`, `MEMBER` or a custom role's id (`api/roles.py:find_role`/`permissions_of` resolve it; `deps.require` goes through them on every request, so editing a role takes effect at once). A user whose role was deleted holds nothing; a role in use cannot be deleted.
- `resource:action`: pipelines `view/create/update/operate/delete`, connections `view/create/update/delete/test/use`, `runs:view`, users `view/create/update/set_role/delete` (`update` is a password reset; role changes are `PUT /users/{id}/role` so each route asks for one permission), roles `view/create/update/delete`, `audit:view`.
  **`pipelines:operate`** (run, pause, resume, disable, enable, cancel a run) is deliberately apart from `update`: an edit can change the delete strategy or the key and destroy destination data, keeping a pipeline running cannot.
  **`connections:use`** (tables, schemas, schema creation) is tenant-wide: whoever holds it reaches whatever any connection's stored credentials reach, and `pipelines:create` implies it. Per-connection access is not built; this is a known gap, not an oversight.
  There is no "navigate" permission: the SPA's menu is derived from the `view` permissions.
- `IMPLIES` says holding the key requires the value (nobody deletes what they cannot see); `tests/test_permissions.py` checks both built-in roles are closed under it, and `permissions.check_permission_set` refuses a custom role that is not (the editor ticks what a permission needs and unticks what needs it, `lib/roles.ts`).
- **Default deny, enforced by a test:** `tests/api/test_route_permissions.py` holds one table of every route and the permissions it asks for, reads them back off the real app, and fails on a route missing from the table, a table entry with no route, or any difference. It also calls every route as signed-out, admin and member. A new route must be added there; routes needing only a login (`/me`, the catalog) are listed apart.
- `/me` and login return `permissions`; the SPA hides what it can't use, the API is the boundary.
  The SPA reads them through `auth/permissions.ts` (`canDo`, `useCan`): `App.tsx` names the permission each route needs (`RequirePermission`, which explains instead of showing the page), `navItemsFor(permissions)` offers a section to whoever may view it, and a button or link that would only 403 is not rendered (pipeline actions by `operate`/`delete`, New pipeline, Edit, connection create/test/delete/open, cancelling a run, the first-run links).
  The role editor (`pages/AdminRoles.tsx`) is a wide card (`.roles-editor`, 960px, name and description side by side, the permission groups in an auto-fill grid that stacks to one column at phone width) and shows each permission by its description and a checkbox only, never its `resource:action` key; actions within a group are ordered view, create, update, operate, delete (`lib/roles.ts`). It inherited the 460px single-column form width at first and was thin and cramped.
  `web/src/auth/permissions.contract.json` is generated from `permissions.py` (`DATAROUTE_UPDATE_CONTRACT=1 uv run pytest tests/test_permissions.py`) and the web tests sign in from it (`test/signIn.ts:signInAs`), so the roles they exercise are the ones the server enforces. Any page that calls `useCan` needs `signInAs` in its test.
  Permissions are read from the database role on every request, never from the cookie, so a change takes effect at once.
- **Who may grant and act on what** (`api/roles.py`, `api/users.py`; the reason a non-admin can hold user and role permissions at all):
  nobody puts in a role, or gives a user, a permission they do not hold (`You can't grant what you don't hold`); nobody resets the password of, demotes or deletes a user whose role allows more than theirs, which is what stops a limited user taking an administrator's account; nobody edits or deletes a role more powerful than their own, or the role they hold; you cannot change your own role or delete yourself; built-in roles cannot be edited or deleted.
  These make a separate "last admin" check unnecessary: whoever acts holds everything the target holds and is not the target, so someone with that power remains.
  `connections:use` stays tenant-wide, so a custom role holding it reaches whatever any connection's credentials reach; per-connection access is still the open gap.
- **Audit log** (`audit_events`, migration `0013`; role changes are `role.create/update/delete` and a user's role change `user.set_role`; `GET /audit`, `audit:view`, admin only, newest first, a `{items, total}` page clamped like `/runs`, `action` prefix filter; the SPA's `/admin/audit`): who, what and to what for sign-in, connection create/update/delete/create_namespace, pipeline create/update/pause/resume/disable/enable/delete, run trigger/cancel and user create/update/delete.
  Recorded by the **route** after the action succeeded (`audit.record`), so a refused or failed request records nothing. The service commits on its own, so the event cannot share its transaction: a crash between the two loses the event, and a failed audit write is logged and swallowed rather than failing a request that already happened. **Known limit, not exactly-once.**
  The actor (`actor_kind` `user` or `api_key`, `actor_name` the email or the key's name; migration `0019` renamed `actor_email`) and the target name are copied in and nothing references them, so history outlives both. The SPA shows a key as "API key <name>" (`lib/audit.ts:actorText`). Updates record **field names only, never values** (a connection update carries passwords). Not recorded: reads, failed sign-ins, failed key authentications, and what the worker and scheduler do.
- **Routes act on a `Principal`, never a `User`** (`api/principal.py`: `kind`, `id`, `tenant_id`, `name`, `permissions` resolved once per request, `user` only for a person, `label` for messages such as "Cancelled by …").
  `deps.current_principal` builds it and `deps.require` returns it; route parameters are named `actor`. The user and role services still take a `User` (`actor.user`), since only a person can reach them (below).
  `current_user` is left for `/me` and logout: a person's own profile, 403 "API keys have no profile" with a key.
  A later credential acting for a user (an MCP server's OAuth token, with scopes) is a new way to build a `kind="user"` principal with fewer permissions, not a change to the routes.
- **API keys** (2026-10-24, `api/api_keys.py`, `db/models/api_key.py`, migration `0020`; `GET/POST /api-keys`, `POST /api-keys/{id}/rotate`, `DELETE /api-keys/{id}`, `GET /api-keys/permissions`; `api_keys:view/create/revoke`, admins only by default; the SPA's `/admin/api-keys`, `pages/ApiKeys.tsx`).
  A key belongs to the **tenant**, not a user (decided 2026-10-24: automation must outlive the person who set it up, and a shared login account was the alternative), holds its own `permissions` list fixed at creation (not a role, so editing a role never widens keys; change by making a new key), and records `created_by_*` copied in with no FK.
  Grantable: `permissions.KEY_GRANTABLE`, everything but `users:*`, `roles:*` and `api_keys:*` (a leaked key that could make a user, role or key would leave access behind after it was revoked; it also keeps the user and role rules from comparing a key with a person), closed under `IMPLIES` and within what the creator holds. `authenticate` intersects with `KEY_GRANTABLE` again, so a tampered row can't use them.
  `drk_` + `secrets.token_urlsafe(32)`, returned once by create; only `sha256` is stored (`secret_hash`, unique; 256 random bits need no slow hash) and the first 12 characters as `prefix`. Expiry is required, 1–365 days, 90 by default. Revoke deletes the row (the audit log keeps the history).
  **A request presenting a key is judged by the key alone**: the cookie is ignored, and an unknown or expired key is 401 with `WWW-Authenticate: Bearer`, never a fall back to the session.
  Presenting a key means exactly `Authorization: Bearer drk_…` (`api_keys.presented_key`), and **the same function decides the CSRF exemption**: a browser can't add that header cross-site without a preflight the API never grants.
  Any other `Authorization` header is not ours and is ignored, so the session decides and the CSRF check applies: a Basic-auth proxy (browsers re-send Basic credentials on their own, cross-site form posts included) or an SSO proxy forwarding its JWT puts one on every SPA request, and when any header was read as a key every one was refused (the app was unusable behind such a proxy; found in review, never released).
  Never widen the exemption past the key path: a Basic header that skipped the CSRF check would now reach the session. `test_a_cross_site_post_carrying_basic_credentials_still_needs_the_csrf_header`, `test_a_login_proxy_s_authorization_header_leaves_the_session_in_charge` and `test_the_key_alone_decides_even_with_a_session_cookie` hold the three cases.
  `last_used_at` is a guarded update at most once a minute (`LAST_USED_RESOLUTION`). `dataroute_api_key_auth_total{outcome}` counts `ok`/`unknown`/`expired`/`throttled`.
  **Rate limit** (`api/throttle.py:KeyRateLimit`, on `app.state.key_rate_limit`): `Settings.api_key_rate_limit` (`DATAROUTE_API_KEY_RATE_LIMIT`, 600 a minute, 0 = none, at most 10,000 because the limiter keeps a timestamp per request in the window) per key in a sliding minute, checked in `authenticate` after the key is known good (an unknown key spends nothing) and before `last_used_at`; over it, 429 with `Retry-After`, and a refused request doesn't use up the window.
  In-process like `LoginThrottle`, decided over a database counter (2026-10-24): a write per keyed request and a lock hotspot on a busy key, for a limit meant only to stop a runaway script; N replicas allow N times it.
  **Expiry alert** (`alerts.check_key_expiry`, `SchedulerService.check_key_expiry` hourly): one `api_key_expiring` alert to every enabled channel when a key is within `alerts.KEY_EXPIRY_WARNING` (14 days, the SPA's `EXPIRY_WARNING_DAYS`; change one, change the other) of expiring, marked by a guarded update of `api_keys.expiry_alerted_at` like the pipelines' alert columns (a tenant with no channel is marked too). A key whose whole lifetime is 14 days or less never warns; that comparison is done in Python because SQLite can't subtract an interval from a column. The alert has no pipeline and links to `/admin/api-keys`.
  `tests/api/test_route_permissions.py` also calls every route with a key holding all of `KEY_GRANTABLE` and expects 403 on exactly the user, role and key routes.
  **Rotation** (`POST /api-keys/{id}/rotate`, `api_keys:create`, audited `api_key.rotate`): the same key (id, name, permissions) with a new secret and a new expiry (`expires_in_days`, 90 by default); the old secret stops working at once, with no overlap. It takes what creating the key would (every permission it holds, `_clean_permissions`), resets `last_used_at` and `expiry_alerted_at`, and makes whoever rotated it the creator (`created_by_*`, `created_at`), since they hold the only copy of the secret. A name is unique per tenant, so the 409 on create points at rotation.
  **Keys outlive their creator** (the point of tenant keys), so incident response has to find them: `ApiKeyOut.created_by_id`, the API keys page's Created by filter (`?created_by=<user id>`), and `components/KeysMadeBy` in the delete-user and reset-password dialogs, which names the user's working keys and links to that filter (or, for someone without `api_keys:view`, says in general terms that their keys keep working). Nothing revokes them automatically.
  The SPA shows a new or rotated key in a `ConfirmDialog` with `dismissible={false}` (no Cancel; Escape and the backdrop do nothing), since closing it loses the key; it is never put in a draft, the URL or storage.
  Known limits (README): the rate limit is per process and one number for every key, no IP allowlist, and `connections:use` is tenant-wide for keys as for users.
**OAuth/SSO is a later add** (`deps._session_user` is mechanism-agnostic, so new login routes slot in without touching the rest). Secrets = **encrypted DB table** (Fernet).

**Visual mockups must render in the app's real fonts** (UX review UX-01). The brainstorm
companion's frame template sets only `font-family: system-ui` and loads no web fonts, and none of
the app's web fonts (then Bricolage Grotesque, Hanken Grotesk and JetBrains Mono; now IBM Plex Sans
and IBM Plex Mono) is installed locally — so every mockup
approved before 2026-10-11 was seen in SF / Helvetica / Courier, and its typography was never
really approved. Every mockup fragment must start with the Google Fonts `<link>` copied from
`web/index.html` (the single source; don't paraphrase the URL), and use the token hex values from
`web/src/index.css`. Check the result with Chrome's `CSS.getPlatformFontsForNode` (via CDP), not
`document.fonts.check()`, which returns true when no face is registered at all. Re-approve the
typography of any older mockup before treating it as a spec.

**Build status** (built in small TDD-committed slices; all three phases are done):
- **Engine additions and the FastAPI service (`dataroute.api`): done.**
  Auth, catalog (`/catalog/connectors`, `/catalog/options`), connections (CRUD + `test`/`streams`/`schema`), pipelines (CRUD, pause/resume/disable/enable, `/pipelines/validate`) and runs: `GET /runs`, `GET /pipelines/{id}/runs`, `POST /pipelines/{id}/runs` (trigger), `POST /runs/{id}/cancel`.
  Runs are tenant-scoped, filterable by pipeline and status, newest first; there is no `GET /runs/{id}`.
- **React SPA (`web/`, Vite + React 19 + TS): done.**
  App shell and auth, connections (a form rendered from `config_schema`, `x-secret` as a password field, Test/Delete, edit), the catalog-driven wizard, and run monitoring (`components/RunsTable` triage pills and expandable errors, `lib/runs.ts` helpers; Overview, global Runs, the `/pipelines/:id` detail page).
  Exercised end to end against a live `dataroute-api` container with real Postgres, and in a real browser (2026-08): login, the wizard, run monitoring, the pipeline actions, the Vite `/api` proxy and cookies.
  The production web image is `web/Dockerfile --target web` (nginx; `/api/*` to `$API_UPSTREAM` with the prefix stripped, `index.html` for every other path, a missing `/assets/` file is a 404): `web/check-image.sh` tests it against a stub API and CI's `web` job runs it.
  The default target stays the Vite dev server, so compose is unchanged; keep `dev` the last stage.
  The vitest count grows with the suite: check `cd web && npm test` rather than trusting a number here.
  - **Dev:** `cd web && npm run dev` (Vite :5173 **proxies `/api` only** → `:8000`, stripping
    the prefix, so cookies are same-origin, no CORS; target overridable via
    `VITE_API_TARGET`). **All SPA API calls go under `/api`** (single prefix applied in
    `api/client.ts`; API routes themselves stay unprefixed).
    **Async state is latest-request-wins** (`lib/latest.ts:useLatestRequest`): each fetch takes
    a ticket and only the newest may set state — a slower response for a page, filter or source
    the user had already left overwrote the newer one (review M-22). Use it for any fetch whose
    inputs can change while it's in flight.
    **A page's requests each get their own error slot** (`lib/errorSlots.ts:useErrorSlots`): with one shared error, a request that succeeded cleared another's failure (`Runs`: a good runs fetch hid a failed pipelines load); a list page's own reload clears its error on success (`Pipelines`, `Connections`, `AdminUsers`).
    **A page keyed by a route param is remounted on it** (`PipelineDetail`, `PipelineEdit`, `ConnectionEdit` render an inner component with `key={id}`): the router reuses the instance when only the id changes, which kept the previous object's data, page and filter on screen and let its late responses overwrite the new one.
    **Screens follow a run in flight by polling** (`lib/usePolling.ts`, 3 s): `Pipelines`, `Overview`, `Runs` and `PipelineDetail` re-fetch only while something on screen is QUEUED, CLAIMED, RUNNING, STAGED or MERGING, so polling starts when a run appears (Run now, or a reload that finds one) and stops by itself when everything has finished; a hidden tab doesn't poll and refreshes once when it is visible again.
    Each fetch is latest-wins, so a slow poll can't overwrite a newer reload.
    `components/StageProgress` shows where a run is as five segments (the stages in `lib/runs.ts:STAGES`, which also defines `isActive`) and deliberately no percentage: the total is never known.
    The Extract column of a running row is a live count: the executor sets `records_extracted=0` on the RUNNING transition (a run handed back or reclaimed keeps its partial count while queued) and writes it, fenced, after each staged batch (`batch_size`, default 1000); STAGED writes the total.
    A FAILED run therefore shows the rows staged before it failed in its own row; the record totals on Overview and pipeline detail leave it out (successful runs only).
    Measured at 1.5 M rows and the default batch: about 0.3 s (3%) on a 9 s extract, inside the old code's own spread.
    **Known limit:** a screen with nothing in flight doesn't poll, so a run the scheduler starts while it is open appears on the next reload or action.
    **One focus indicator** (UX review UX-04): a global `:focus-visible` 2px solid `--accent` outline at
    2px offset (≥3:1 on every surface in both themes); destructive confirm buttons recolour it to
    `--danger`. Don't add per-component focus rings or `outline: none` on controls — the old
    button-only halo measured 1.1–2.2:1 and links fell back to the browser's blue ring. The shell
    starts with a "Skip to content" link to `<main id="main" tabIndex={-1}>`. Every page has exactly
    one `h1` — its title (or `Breadcrumb`; on Login, the wordmark); card and dialog titles (wizard
    step, `ConfirmDialog`) are `h2`. Pages used to start at `h2` with no `h1` (UX review UX-33). `ConfirmDialog` cannot be dismissed (Escape, backdrop, Cancel) while `busy`, ignores a backdrop click that began as a press inside the dialog (a text drag), and wraps Shift+Tab from its container.
    **Native controls follow the app theme** (UX review UX-06): each theme block sets `color-scheme`
    (`dark` on `:root`, `light` on `:root[data-theme='light']`). Without it the browser picked from
    the OS, so radios, checkboxes, spinners and scrollbars rendered white on a dark app.
    **Text tokens meet WCAG AA** (UX review UX-03): `--text`, `--text-2`, `--muted` and the status
    colours keep ≥4.5:1 on `--bg`, `--surface` and `--surface-2` in both themes — dark `--muted` was
    3.55:1 on table headers. Check a new or changed token against all three. Light `--accent` is
    `#4b790f` (was `#4d7c0f`: 4.49:1 on `--surface-2` and 4.39:1 on the primary-key tag's
    `--accent-soft` fill); its only text use is that tag, so check accent text on `--accent-soft` too.
    **A form's primary action is a `type="submit"` button inside a real `<form onSubmit>`** (UX review
    UX-02): the primary style is `.form .actions button[type='submit']`, so a `type="button"` primary
    rendered as an unstyled browser button (connection form, create user). Use `noValidate` and gate
    submission in `onSubmit`; every other button inside the form must be `type="button"`.
    **The wizard has a URL** (UX review UX-07): `/pipelines/new` (`pages/PipelineNew.tsx`), with the
    step in `?step=N` (1-based; a step the draft hasn't reached is capped to the first incomplete one,
    replacing the URL); only an integer names a step, so `?step=2.5` is step 1 and is normalised in the URL — a fractional index matched no step and rendered an empty card and the choices in a `sessionStorage` draft (`wizard/draft.ts`, type-checked on
    load, cleared on create and Cancel). A restored connection that no longer exists is dropped with
    the table, key and cursor that hung off it. "Add a connection" links to
    `/connections/new?from=wizard`, which returns to the wizard. It used to be state inside
    `/pipelines`, so a reload, browser Back or that link threw every choice away.
    **Run triage leads with the verdict** (UX review UX-08): the expanded run shows
    `lib/runs.ts:errorHeadline` (the last exception line of the stored `traceback.format_exc()`,
    module path dropped, and the class name too for `PipelineConfigError`, whose message is written
    for the user), then `retryLine` (CONFIG_ERROR is terminal; FAILED gives "Attempt N of M" and
    whether another attempt is coming), with the full traceback in a closed `<details>`. The retry
    state comes from the API, not the SPA: `RunOut` carries `max_attempts` (`max_retries + 1`),
    `scheduled_for`, and for FAILED runs `retry` (`exhausted` | `retried` | `pending` | `superseded` |
    `inactive`) and `next_attempt_at`, computed by `api/runs.py:_retry_state` beside the scheduler's
    rule (only the latest run of an ACTIVE pipeline is retried, while `attempt <= max_retries`, and
    the retry is the very next run, at `attempt + 1`). Change one, change the other.
    **Runs table typography** (UX review UX-09): pipeline names in the UI face at medium weight
    (`td.pipeline-cell`), Started as a short mono date (`lib/runs.ts:shortWhen`, "Oct 11, 8:50 PM" —
    the expanded panel keeps full timestamps), and `th.num` headers in the UI face, right-aligned
    over their figures; only the numbers themselves are mono. Extract and Write show a real `0` for a SUCCEEDED run (every phase was reached) and a dash otherwise, since the counts default to 0; Skipped keeps the dash.
    **The connection form renders the connector's `config_schema`** (UX review UX-10), so presentation
    lives in the schema: every property has a `title` (the label; the key, sentence-cased, is only a
    fallback), free-text fields have `examples` (the first is the placeholder), `user` carries
    `"x-group": "credentials"` (filed with the `x-secret` password under Credentials), and
    `"x-pair": true` puts a field on the row of the one before it (Host+Port, Database+Schema), so
    property order is layout order. `tests/connectors/test_validation.py` holds every connector to
    this. JSON Schema ignores these keywords, so validation is unchanged. Single column, max-width
    460px; `Name *`; roles read Source/Destination.
    A new connection starts with two groups of the wizard's option cards (`fieldset.picker-step`, `.choice-grid`): Role, as radios with a line on what each is for, the chosen one ringed in the accent, then Connector, as buttons with a chevron because picking one moves straight on to its settings.
    A connector card is titled by its product name with the key beneath in mono, and the summary over the form names it the same way: the name is the connector's own `display_name` (`BaseSource`/`BaseDestination`, `PostgreSQL`, `SQL Server / Azure SQL`), published by `/catalog/connectors` (the key when a connector declares none; `test_validation.py` requires every connector to declare one), where the SPA used to keep a hard-coded list that a new connector was missing from.
    It was a segmented toggle whose choice was one shade of fill (invisible in the light theme, and announced as two plain buttons) over grey cards like the inputs.
    While choosing, the form is not a card (`.form.picker-page`, `--w-form-wide`): the cards stand on the page like pipeline detail's, on `--surface` with `--shadow-sm` (the chosen one's accent wash laid over that surface, not over the backdrop), in a grid of at least 240px columns, so "SQL Server / Azure SQL" fits on one line; inside the 460px card they were 200px, wrapped, and were cards on a card.
    Once a connector is picked the settings are the usual 460px card.
    A field with an `enum` (sslmode, the ODBC driver) is a plain radio group (`.radio-row` of `.radio-inline`, even thirds past three options): the radio's accent dot marks the choice, with no box per option; each used to be a bordered box ringed and tinted in the accent when chosen.
    **Where a pipeline reads and writes is the server's answer** (`PipelineOut.reads_from` and `writes_to`, each `{namespace, table}`): `api/pipelines.py:_places` runs `effective_source` and `effective_target` (the executor's own rule, both built on `validation.effective_namespace`: the pipeline's value, else the connection's, else the connector's default, which the "taken tables" matching uses too), with one query for all the source connections and one for all the destinations, and the list and detail only display them through `lib/target.ts:writesToText`; a connector that is no longer installed gives `{namespace: null, table}`.
    **The Pipelines list shows health** (UX review UX-11): a Last run column (status pill + relative
    time, "Never" without one), a Route column (`src.orders → dst.orders`, each end capped at 13ch, the whole route the tooltip; it replaced separate Stream and Writes to columns), the pipeline's status beside its name only when it isn't Active (a column of "Active" cost the 84px the name needed at 1280px), the schedule as a cadence (`lib/schedule.ts:scheduleText` — "every
    15m", "SLA 1h", "Manual", with `scheduler/evaluator.py`'s defaults for omitted keys) and a
    client-side name filter. A row's `onClick` navigation skips clicks that came from its own link (`closest('a')`): the click bubbled and navigated twice, and a ctrl/cmd-click on the link also moved the current tab. `PipelineOut.last_run` (`{id, status, queued_at, completed_at}`) comes
    from one latest-run-per-pipeline window query (`api/pipelines.py:_latest_runs`); every endpoint
    that returns a pipeline includes it.
    **Pipeline detail is a key/value grid** (UX review UX-12): the route label (`components/RouteLabel`, each connection linked) heads the card, the status sits under the title like a list page's subtitle (not among the action buttons), then a `<dl class="kv">` with sentence-case
    keys — Read, Write, Delete, Primary key, Cursor (INCREMENTAL only), Schedule (as a cadence),
    Next run (when there is one), Description (when set) — laid out as tiles, each pair in its own `div` with the key above the value, in an `auto-fit` grid of at least 112px columns, so the seven settings share one row from 1280px up and two columns on a phone (one column of key/value rows left most of a wide card empty); the description is a second `dl.kv` below, because an item spanning `1 / -1` keeps every auto-fit column and brings the empty space back —
    and a health line: the pipeline's `last_run` plus "N of the last M runs
    failed" (FAILED + CONFIG_ERROR) from its own `limit: 20` runs request, separate from the paged,
    filterable table.
    Between the tiles and the health line, the homepage's metric strip (`.metric-strip.totals`, flattened into the card) gives Records read, Inserted, Updated and Deleted from `GET /pipelines/{id}/stats` (`runs:view`; `api/runs.py:pipeline_stats`): sums over the pipeline's **successful** runs only, since a failed run's extract count is partial and its retry reads the same rows again, added up by the server so they don't move with the table's page.
    `changes_counted_since` is the first successful run with change counts; the strip says "since <date>", or "not recorded yet" when the pipeline has only older runs.
    Overview's strip starts with the same four cells, tenant-wide, from `GET /runs/stats` (`runs:view`; `api/runs.py:run_stats`): both endpoints are `_stats` over a different scope and answer `RunStatsOut`, and both pages render `components/RecordTotals`, so the rule can't drift between them.
    Overview reloads them with its runs, so polling moves them as runs finish; its Succeeded and Failed cells still count the recent runs listed below and say "of the last N runs".
    (Overview used to add up the last 50 runs of every status in the browser, failed runs' partial extracts included.)
    **Run charts** sit between the card and the run history, over the last 30 successful runs (their own `pipelineRuns(id, {status: 'SUCCEEDED', limit: 30})` request): "Rows per run" (lines: read, inserted, updated, deleted) and "Run timing" (stacked columns: queued, extract, merge, from `queued_at`/`started_at`/`staged_at`/`completed_at`).
    Built with **Recharts** (`components/RunCharts.tsx`, the data in `lib/runCharts.ts`), loaded with `React.lazy` so its ~110 KB gzipped reaches only this page (the main bundle stayed at ~104 KB).
    Colours are `--chart-1…7` in both theme blocks, taken from the data-viz reference palette and run through its validator against `--surface` in each theme with `--pairs all` (lines cross, so any two series can meet): 1–4 the row series (blue, green, yellow, magenta), 5–7 the timing ones (orange, aqua, violet), so no colour means two things on one page.
    Every colour is at least 3:1 on its surface: the light theme's yellow, magenta and aqua are the reference steps darkened in OKLCH (same hue and chroma), where the originals were 2.1–2.7:1 on white.
    The rows were orange and yellow beside each other before, nearly identical to deutan vision (ΔE 4.8 dark, 1.4 once the yellow was darkened); no four of the seven hues clear ΔE 8 for every pair in both themes, and the closest pair left, green and yellow, is ~7 (protan), so Updated also has square markers and a square swatch (`Series.square`).
    Every chart keeps a "View as table" `<details>` with every value (a `table.grid`, so it has phone cards and `data-label`s), and a legend in text colours: never colour alone.
    A run from before the change counts shows "—" in the table and a note under the chart, never a zero; the x axis shows times of day when every plotted run falls within one day (dates repeated "Oct 23" otherwise).
    **Next run is the scheduler's own answer**: `scheduler/evaluator.py:upcoming_run(pipeline, last_run)` is the single rule for what is queued next (`UpcomingRun(at, attempt, kind)`, `kind` = `scheduled` | `retry`, or `None` for a pipeline that isn't ACTIVE, a MANUAL one with nothing to retry, or one with a run in flight).
    Both scheduler passes read it, each acting only on its own `kind` and keeping their order, and `PipelineOut.next_run` is built from it with the latest run `_latest_runs` already loads.
    Don't restate the rule anywhere else; `api/runs.py:_retry_state` answers a different question (what became of a past failure).
    A run's `scheduled_for` equals the `at` predicted for it (checked against a real scheduler over five consecutive runs).
    The page shows `lib/schedule.ts:nextRunText` ("in 12m", "due now", "Retry, attempt 3, in 2m"), re-evaluated every 15 s by `lib/useNow.ts`, and polls once the time has come so it finds the run the scheduler queues; if the scheduler is down it keeps polling every 3 s while the tab is visible.
    The time is a prediction: a tick runs every `scheduler_interval_seconds` (10 by default), so "due now" can lag, and a run that finishes or fails changes the answer.
    **One breadcrumb, and related objects link to each other** (UX review UX-13): every detail, edit
    and new page heads itself with `components/Breadcrumb` — `Section / Object / Action` (Pipelines /
    name / Edit, Connections / name / Edit, Pipelines / New pipeline), the last crumb
    `aria-current="page"`; list pages keep a plain title. A run's pipeline name links to the
    pipeline (the link stops propagation so it doesn't toggle the row), and pipeline detail's source
    and destination link to their connection pages. `RunsTable` now needs a router in tests.
    **Row actions name their object** (UX review UX-14): an icon button repeated per row carries the
    row's name in its `aria-label` — "Run orders now", "Pause schedule for orders", "Disable orders",
    "Delete orders", like Connections' "Test demo-src" — while `title` keeps the short visible
    tooltip. Identical names made a screen reader announce five "Run now" buttons in a row. Every
    row delete is `components/DeleteButton` (trash `btn-icon danger`, `label` + `title`) — Users had a
    red text link and the icon was copied per file (UX review UX-26).
    **ⓘ tips are buttons beside the label, not inside it** (UX review UX-15): each connection-form
    field is a `div.field` holding a `<label htmlFor class="field-label">` (title only; the `*` is
    `aria-hidden`, `required` carries it), a `<button class="tip" aria-label="About <title>">`
    followed by a `role="tooltip"` `.tip-text` shown on `:hover` and `:focus` (hidden with
    `visibility`, so `aria-describedby` still reads it), and the input with `aria-describedby`
    pointing at that text. No `title`. Inside the label the tip's text became part of every field's
    accessible name ("Host * ⓘ Database server hostname…"), a hover-only span shut out keyboard and
    touch users, and `title` doubled the tooltip. A button can't sit inside a `<label>`, which is
    why the field is a `div`; `.field-pair` children are matched by position, not as `label`.
    **Every `table.grid` sits in a `div.table-scroll`** (UX review UX-17): the wrapper scrolls
    sideways, clips the corners and carries the shadow, so a wide table pans inside its box instead
    of the whole content pane (at 375px Pipelines measured 807px wide). The table itself must not be
    `overflow: hidden`, or a sticky cell inside it never sticks. Columns go in two tiers: `wide-col`
    is hidden below 1600px (Pipelines: Read, Write) and `opt-col` up to 1023px (Pipelines: Route, Schedule; Runs:
    Duration, Skip). `actions-cell` is sticky on the right at every width, with a fade the panned row slides under,
    so a table wider than its box never carries its actions off-screen; every table with row actions uses it
    (Users didn't, and its buttons were off-screen on a phone). New tables get the wrapper, an `actions-cell`
    for row actions, and their low-value columns a tier.
    **Up to 640px a list table is a stack of cards, not a sideways pan** (`index.css`, `table.grid:not(.col-table)`): each row is a two-column card, the first cell its full-width title, every other cell labelled from its own `data-label` (which must equal its column header; `test/cards.ts:expectCardLabels` checks it in each list page's test), `card-full` cells (Pipelines' Route, a role's Description, audit Details) and the actions take the full width, and the actions sit on the right under a hairline instead of sticky.
    The column tiers don't apply to cards: a card shows every column, `wide-col` and `opt-col` included (the card rule outranks the tier rules), since it stacks them instead of squeezing them.
    A cell a card should leave out says so itself with `card-hide` and carries no `data-label`: a run's Duration and Skip, which made every run card six fields tall, and an audit event's Details when it has none (a sign-in, a create), which showed the label over nothing.
    The primary-key picker (`table.grid.col-table`) stays a table and still pans in its wrapper: its checkbox columns only read as a grid.
    A new list table needs `data-label` on every cell but the first, the actions and any `card-hide` cell.
    Not checked: whether a screen reader still announces a CSS-restyled table as a table on every browser.
    **Up to 1023px the sidebar is a drawer behind a menu button** (it was 640px, which left a tablet about 540px beside the sidebar; `DRAWER_QUERY` in `Layout.tsx` and the media query in `index.css` must agree) (`components/Layout.tsx`): a slim `.topbar` carries the brand and a three-line `.menu-toggle` (`aria-expanded`, `aria-controls="sidebar"`, label "Open menu"/"Close menu"), and the sidebar slides in from the left over a `.sidebar-backdrop`.
    It closes on a link, the backdrop, Escape (focus returns to the button) and on leaving drawer width (`matchMedia`); opening moves focus to the first link.
    A closed drawer is `visibility: hidden` (set after the slide-out), not just off-screen, so its links are out of the tab order and the accessibility tree; the top bar, the button and the backdrop are `display: none` above 1023px, and the drawer's own brand is hidden below it, so one brand shows at any width (the DOM holds two, so tests use `getAllByText('DataRoute')`).
    While it is open the page behind (`main` and the skip link) is `inert`, so focus and screen readers stay out of it, and Tab and Shift+Tab loop through the button and the menu's links (a focus that has strayed outside comes back to the button); checked with the real keyboard, since jsdom doesn't implement `inert`.
    **A disabled wizard button says why** (UX review UX-18): `Wizard.tsx:blocker` returns the first
    unmet requirement in the order the step shows its fields ("Pick a cursor column for
    INCREMENTAL.", "Pick at least one primary-key column.", "Give the pipeline a name."); it is
    both the gate (`disabled={Boolean(why)}`) and the text under the buttons, which Next/Create
    reference with `aria-describedby`. One function, so the button and its reason can't disagree.
    The primary key and cursor carry a `.req` "Required" tag.
    **The source's own primary key is used when it has one**: `SourceSchema.primary_key` (the PRIMARY KEY constraint's columns in key order, empty for none or a view; a unique index that is not the primary key doesn't count, and Postgres `INCLUDE` columns are left out; Postgres reads `pg_index`, SQL Server `sys.indexes` with `is_primary_key`) goes out in `/streams/{stream}/schema` as `primary_key`.
    The wizard holds only what the user ticked (`pkEdit`) and the source's key (`sourceKey`); the effective key is derived (`sourceKey` if it has one, else `pkEdit`), so the key is preselected and `ColumnTable` shows it `locked` (disabled, with a "taken from the source's own key" note) and there is nothing to keep in sync; a table without a key stays editable, and changing the table starts over.
    The edit form uses it too, but only where that changes nothing: the key is locked when the pipeline's saved key is the same set of columns as the source's (`keyLocked`), and a pipeline on a different key stays editable with a note giving both keys (`keyDiffers`).
    Locking a different key would rewrite it on the next save of anything, a rename included; if the schema can't be read nothing is locked.
    **Picking CDC lists the source's prerequisites** (UX review UX-19): a source declares
    `BaseSource.cdc_prerequisites: list[str]` (default `[]`; `PostgresSource`: wal_level=logical,
    wal2json installed, wal2json in `output_plugin_libraries` from 16.15, a REPLICATION user),
    `/catalog/connectors` publishes it for sources that offer CDC, and `BehaviorStep` shows it in a
    `role="note"` under the read strategies while CDC is selected (wizard and edit form). It is the
    human-readable twin of `cdc_prerequisite_problems()`, which checks the live source at
    pre-flight — keep the two in step.
    **One design system, all tokens** (UX review UX-16; visual design review 2026-10-12). Everything in `index.css` comes from the
    scales at the top of `:root`; a literal is a bug:
    - spacing `--space-1…12` on a 4px grid (4·8·12·16·20·24·32·40·48);
    - type as size/line-height pairs: `--fs-sm`/`--lh-sm` 12/16 (labels, table headers, meta),
      `--fs-base` 14/20 (UI and table text), `--fs-md` 16/24 (section and card titles, brand),
      `--fs-lg` 18/24 (dialog titles), `--fs-xl` 22/28 (page titles), `--fs-2xl` 28/32 (metric figures);
      `--fs-xs` 11 exists for counters only and nothing renders it today. A rule that sets a size
      sets that step's line-height;
    - weights `--fw-regular` 400, `--fw-medium` 500 (controls, nav, labels), `--fw-semibold` 600
      (titles; `strong` too). No 700;
    - control heights `--h-xs/sm/md/lg` 24/28/32/36 and table rows `--row-h` 32 — `--row-h-actions`
      40 on any table with a `.row-actions` cell (Pipelines, Connections, Users), so 28px action
      buttons in neighbouring rows sit 12px apart instead of 4. Icon buttons are outlined (transparent
      fill): filled, they matched the header band. Every button,
      input and select takes a height token and centres its content with inline-flex — never
      vertical padding;
    - radii `--radius-sm/md/lg/full` 4/6/8/999;
    - layout: a page is at most `--w-page` 1440px wide (on a 1920px screen a run's pipeline and status sat 1000px
      apart); a form is `--w-form` 460px (single column) or `--w-form-wide` 960px (wizard, pipeline edit, role editor),
      where there were three widths; every group of buttons (form actions, row actions, pager, dialogs) is
      `--gap-actions` 12px apart, where they were 4, 8 or 16;
    - elevation: in-page surfaces (cards, tables, the metric strip) take `--shadow-sm`, overlays
      (dialog, popover, toast, tooltip) `--shadow-overlay`. Every such surface, and the login card, is
      outlined in `--border-container` (dark `#353a44`, 1.73:1 on `--bg`; light `#c4c4ba`, 1.68:1);
      `--border` (1.21:1) stays for dividers and the panels nested inside them. In the dark theme both
      shadows also carry a 5% white inset along the top edge. Before this a dark card was 1.08:1 on
      the page and its border 1.21:1, so it had no visible edge (the honeycomb, once behind it, made
      that worse). From the "glass" review (2026-10-24) only that edge was kept: translucency needs
      a busy backdrop and breaks the text-contrast checks, and a lime ring on every element made a
      focused field or a selected option look like all the others, since lime is signal only.
      Text inputs, textareas and Select triggers are outlined in `--border-control` (dark `#626874`,
      light `#8a8a80`: at least 3:1 on `--bg`, `--surface` and `--surface-2`, WCAG 1.4.11), and
      hover moves it to `--muted`. On `--border` an empty field measured 1.06–1.29:1 and could not
      be seen. Measured but left as they are: native checkboxes and radios (drawn by the browser,
      4.3–5:1), icon-button glyphs (8.5–9.6:1), and option cards and preset chips, which their
      radio or their text identifies; their selected state is lime and passes.
    Fonts are IBM Plex Sans (interface and headings) and IBM Plex Mono (identifiers, code), chosen
    on 2026-10-12 over Geist, Inter and Hanken + JetBrains Mono from live renders. Primary buttons are
    the neutral `--primary-bg`/`--primary-fg`; lime is signal only (focus, active nav, selection,
    brand, the PK tag, switches). Tables: a filled container with a tinted header band and the
    plain hover highlight (no animation: the wipe-in was removed as distracting, 2026-10-23); `th`/`td` shrink to content and the one `.grow` column takes the rest and truncates.
    Every table has a `.grow` column (run history, which had none, spread its columns evenly across the width),
    and any other value that can be long sits in a `.cap` span that ellipsizes it at `--col-cap` with the full
    value as its `title` (a block inside the cell: browsers ignore `max-width` on a cell). Uncapped, one
    63-character table name widened its column to 545px, squeezed the name to 160px and pushed Last run and
    the actions off-screen at 1280px.
    The surfaces, borders and hue-cycling login are the pre-2026-10-12 ones: the
    user kept that review's spacing, sizing, fonts and neutral primary buttons but not its other
    visual changes.
    Signed in, the page is a solid `--bg`; the honeycomb is a bloom in the sidebar's top-left corner, behind the brand (`.sidebar::before`, over an accent wash in `::after`; the sidebar is `isolation: isolate` so they paint above its background).
    It used to bloom from the content area's top-right with four patches across the page (2026-10-23); the login page keeps its own lattice.
    Sidebar links have no fill, which sat oddly on the honeycomb: hover only brightens the text, and the selected link is marked by a 2px accent bar at the sidebar's edge (like the warning bars' 2px), the accent icon and semibold text (`.nav-item.active`). Icons are inline SVG at
    `--icon-sm/md` with stroke 1.5 — never a Unicode glyph the fonts may not carry (ⓘ and ▸ rendered
    in Hiragino and Menlo).
    **Enums are shown in words where a user picks or reads a state** (UX review UX-25): run statuses
    through `lib/runs.ts:statusLabel` ("Config error") in tables *and* the status filter, roles as
    "Admin"/"Member" (`AdminUsers.tsx:ROLES`). Read strategies, write modes and delete strategies
    stay as their enum names — they are the technical vocabulary the wizard teaches.
    **Their badges differ per value** (`lib/behaviorTags.ts:behaviorTagClass`, `.tag.tone-blue/violet/magenta`, inks `--tag-*` in both themes): within each setting every value looks different (FULL_LOAD, MERGE and IGNORE keep the neutral tag; INCREMENTAL and APPEND blue; CDC and SOFT_DELETE violet; REPLACE and HARD_DELETE, the two that remove destination rows, magenta), so a Read or Write column can be scanned.
    Hues repeat across settings, which is safe only because each tag sits under its own column or tile label. The tones avoid the status colours, the lime and the chart series; the wash is the ink at 14% mixed with transparent, and the ink is ≥4.5:1 on it over `--surface` and `--surface-2` in both themes.
    Connector, role and "Built in" tags stay neutral: roles are unbounded (custom roles) and none of them is a behaviour.
    **Lists are `null` until loaded** (review L-23): a table shows "Loading…" before the first
    response, its empty-state copy only after a response with no items, and neither after a load
    error (`lib/listState.ts:listStatus`; `RunsTable` takes `runs: Run[] | null` + `error`). Starting
    lists at `[]` showed "No pipelines yet" while loading and beside load errors. An empty result
    under an active filter is a third state: `RunsTable` takes `onClearFilters`, passed only while a
    filter is set, and then says "No runs match these filters · Clear filters" (UX review UX-21). `Pagination` moves to the last page that exists when a shrunken result leaves the current one past the end, and `pageRange` reads such a page as the last (it showed "21–15 of 15").
    `request()` turns FastAPI's 422 `detail` list into `field: msg; …` (it rendered
    `[object Object]`), and reports any 401 except from `/auth/login` through `onUnauthorized`,
    which `AuthContext` uses to drop the user — a session revoked mid-use (M-01 makes logout and
    password resets do that) used to leave a signed-in shell erroring on every page (review M-23).
    When it drops a user who *was* signed in it sets `signedOutReason`, which Login shows as a
    `role="status"` notice; a never-signed-in 401 or a deliberate sign-out sets none (UX review UX-31).
    The initial `/me` sets one too when it fails with anything but a 401 (server down, a 500) — "Could not check your session (…)" — since the plain sign-in page made a valid session look like a sign-out.
    `POST /auth/logout` without a session is a 204 (`test_logout_without_a_session_is_a_204_not_a_401`), so signing out with an expired cookie never hits the 401 handler.
    Proxying bare paths like
    `/pipelines` shadowed the SPA's own routes — a hard refresh returned the API's JSON
    instead of `index.html`; any prod reverse proxy must forward `/api/*` with the prefix
    stripped and serve `index.html` for everything else. `npm run build`, `npm test`
    (vitest), `npm run lint` (clean as of review L-30 — keep it that way; CI's `web` job runs it, with `npm test` and the build, on every pull request).
    **Formatting is Prettier's** (`web/.prettierrc`: no semicolons, single quotes, 110 columns, the closest fit to the hand-formatted code it replaced; `prettier` pinned exactly, unlike the other dev dependencies, because Prettier changes its output in minor releases): `npm run format` rewrites `src`, `npm run format:check` is the CI step, so run `format` before committing.
    Never run Prettier on these files without the config: its defaults (double quotes, semicolons, 80 columns) rewrite every line.
    The one-time reformat is listed in `.git-blame-ignore-revs`, which GitHub's blame honours; locally run `git config blame.ignoreRevsFile .git-blame-ignore-revs` once per clone. The two auto-correct effects carry a reasoned
    `react-hooks/set-state-in-effect` disable; `only-export-components` allows the `useAuth`/`useToast`
    hooks and `navItemsFor` beside their components. `node_modules`/`dist` gitignored. Note: tsconfig has `erasableSyntaxOnly`
    (no TS param-properties).
  - **Whole-stack:** `docker compose up --build` (repo root) → db/migrate/api/worker/
    scheduler/web. SPA at **http://localhost:5180**, sign in `admin@dataroute.dev` /
    `password123`, or `member@dataroute.dev` / `member123` to exercise the role gate by
    hand. The migrate one-shot seeds both users into **one tenant**, and a demo
    `src.demo_customers` table into the separate **`demo-db`** service (`DATAROUTE_DEMO_DB_URL`;
    point connections at host `demo-db`, db/user/password `demo`/`postgres`/`demo`, schema
    `src`/`dst`).
    Sources never use the control-plane `db` (connectors refuse it).
    Destinations may in this stack, because compose sets `DATAROUTE_ALLOW_CONTROL_PLANE_DESTINATION=true` for the API and the worker — still never the schema holding DataRoute's own tables.
    Dev secrets only.
    `scripts/seed.py` passes `role` **explicitly** — the `User` model
    defaults to `MEMBER`, so omitting it seeded an "admin" with no admin rights, and since
    `/users` requires an admin a fresh DB then had nobody who could promote anyone
    (`tests/api/test_seed.py` is the regression).
  - (`Dockerfile.api` exists — serves `:8000`, verified on arm64.)

**API conventions:**
- Package `dataroute.api`: `app.py` `create_app(engine=None, session_secret=None, secret_key=None)` (pass an
  engine for tests); `routes/` (one router per resource, included in `create_app`);
  `deps.py` (`get_session` yields from `app.state.session_factory`; `current_principal` reads
  an API key from `Authorization`, else `request.session["user_id"]`, 401 otherwise, **tenant_id comes from the user or key, never the
  client**; `/me` and login return `MeOut` — the user plus `tenant_name`, which the sidebar footer
  shows above the email, UX review UX-35); `security.py` (argon2 hash/verify); `schemas.py` (Pydantic, `from_attributes`);
  `catalog.py` (tooltip copy + matrix constraints — **the single source of truth** for the
  wizard; mirror `connectors/validation.py`). The three are tied by
  `web/src/wizard/matrix.contract.json` (published constraints + the enforced verdict for every
  read × write × delete combination): `tests/api/test_catalog.py` asserts it equals what `catalog.py`
  and `validate_capabilities` produce, and `matrix.test.ts` runs `matrix.ts` over it (review L-21).
  After an intended matrix change regenerate it with
  `DATAROUTE_UPDATE_CONTRACT=1 uv run pytest tests/api/test_catalog.py`. Entry point `dataroute-api`.
- **Route/service split** (one rule, review L-32): `routes/<resource>.py` does dependency injection, request/session/cookie handling and response status, and declares a Pydantic `response_model` on every route (`tests/api/test_route_conventions.py` enforces both: a model, not a bare `dict`, and no SQLAlchemy/model imports in routes).
  Everything else — queries, checks, writes — lives in `api/<resource>.py`, which raises `HTTPException` directly (the service layer is deliberately HTTP-aware; there is no separate domain-error mapping).
  Auth follows it too (`api/auth.py`).
  The only body-less routes are 204 deletes, logout, and pipeline delete (204, or 200 with `warnings`).
- **Sessions:** Starlette `SessionMiddleware`, signed cookie, key `Settings.api_session_secret`
  (`DATAROUTE_API_SESSION_SECRET`). It has **no default**: `create_app` raises if it is unset or the
  old published default `dev-insecure-change-me`, since anyone holding the key can forge a session for
  any user (review H-13). Tests pass `session_secret=` explicitly; compose sets a dev value.
  Cookies are signed, not stored, so revocation is **`users.session_version`** (migration
  `0009`): login copies it into the cookie, `current_user` rejects a mismatch, and logout or
  any password change bumps it — ending **every** session that user holds, on all devices
  (review M-01). Cookies are `Secure` by default (`api_session_https_only`; compose sets it
  false for plain-http dev) and live `api_session_max_age_seconds` (12h). API tests use
  `base_url="https://testserver"` because a client won't return a Secure cookie over http.
  `Settings.secret_key` is the Fernet key for secrets.
- **CSRF** (review L-11): every non-GET/HEAD/OPTIONS request must carry `X-Requested-With` (`app.CSRF_HEADER`, checked by middleware in `create_app`; 403 otherwise).
  A cross-site form can't set a custom header and a cross-origin fetch that does needs a CORS preflight the API never grants.
  Before this the body-less POSTs (trigger, pause, `/test`, logout) accepted form posts from any same-site origin, with SameSite=Lax as the only defence.
  The SPA's `request()` sends it on every call; API tests get it from the `new_client` factory fixture (`client` is `new_client()`) — build extra clients with it, not `TestClient(...)` by hand.
- **The docs pages use relative URLs** (`app.py`): `/docs` and `/redoc` are added with `add_route` (not FastAPI's defaults, which ask for an absolute `/openapi.json`) and load `openapi.json`, and the spec declares `servers: [{"url": "."}]` (OpenAPI's default is `/`, the host's root). Behind the web image the API is under `/api` with the prefix stripped, so the absolute URLs reached the SPA and `/api/docs` was a blank page; relative, the same pages work at `/docs` on port 8000 and at `/api/docs`. Checked in a browser both ways, Try it out included. They are Starlette routes, so the route-permission and route-convention tests don't list them.
- **422s don't echo the request** (review L-12): `create_app` replaces FastAPI's `RequestValidationError` handler with one that returns only `loc`/`msg`/`type` per error.
  The default included `input`, so a malformed connection create sent the plaintext password back, where proxy and APM logs captured it.
- **Login hardening** (review M-02): an unknown email is verified against `security.DUMMY_HASH`, so a miss costs the
  same argon2 work as a wrong password (it was ~1ms vs ~30ms, enumerating accounts). `api/throttle.py:LoginThrottle`
  (on `app.state.login_throttle`) allows 5 failures per (client address, lower-cased email) per 15 minutes, then
  429 + `Retry-After`; a success resets the key. Keyed on both so nobody can lock a victim out from elsewhere.
  It is **in-process**: each API replica has its own budget, a restart clears it, and behind a reverse proxy the
  client address is the proxy's unless uvicorn trusts it (`--forwarded-allow-ips`).
- **User input** (review L-10): `UserCreate`/`UserUpdate` require an email of shape `local@domain` (a pattern, not full validation — that needs `email-validator`) and a password of at least 8 characters (`schemas.NewPassword`, mirrored by `AdminUsers.tsx`'s `MIN_PASSWORD`); `""` was accepted on create and silently ignored on reset.
  **Known limit:** emails are unique across tenants because login is by email alone, so a 409 on `POST /users` tells an admin that address exists in *some* tenant.
  No message wording hides that; fixing it needs tenant-scoped logins.
- **Deps:** `fastapi`, `uvicorn[standard]`, `argon2-cffi`, `itsdangerous` are the **`[api]`
  optional extra** (prod / API image) **and** the dev group (so `uv run pytest` has them);
  `httpx` (dev) for `TestClient`.
- **API tests** (`tests/api/`): `conftest.py` builds a SQLite **StaticPool** engine
  (`check_same_thread=False`) + `create_app(engine=...)` + `TestClient`; fixtures `tenant`,
  `user` (argon2-hashed), `client`. Auth-required endpoints assert 401 without login.
- **New models** `User`, `Secret` — add every new model to **`db/models/__init__.py`** (it
  imports all models so any DB-touching process — API/worker/scheduler — gets the full mapper
  registry and FKs resolve; missing this 500s with `NoReferencedTableError`), and to
  `alembic/env.py` + `tests/conftest.py` (for `create_all`). Migrations are hand-written,
  sequential (`0003`, `0004`).
- **Secret resolution is end-to-end:** the API connection-create write path encrypts
  `x-secret` fields into the `secrets` table (`kv:<uuid-hex>` ref); the **worker** builds a
  `ChainedSecretResolver(DbSecretResolver, EnvSecretResolver)` when `Settings.secret_key` is
  set (`build_secret_resolver`), so uuid refs resolve from the DB and legacy `kv:<name>` refs
  fall back to env. The API's `/test`, `/streams`, `/schema` and pipeline delete use the same chain
  (`secrets.db_then_env_resolver`) — a DB-only API resolver failed `/test` for a legacy connection that
  runs fine — and `/test` resolves inside its try, so an unresolvable ref is `ok:false`, not a 500 (review L-06).
- **The API image needs the connector drivers** (psycopg2, pyodbc/msodbcsql18) because
  `test`/`streams`/`schema` run real `connect()`/`discover()` (`Dockerfile.api` installs them).
