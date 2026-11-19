# Operations: images, probes, metrics, logs, run limits, retention, alerts

Moved verbatim from CLAUDE.md on 2026-10-24. This is the record of why things are the way they are: measurements, incidents, review findings (`review M-14`, `UX review UX-08`) and the history behind each rule. Sessions don't load it and it is not kept current: the rules are in `CLAUDE.md`, `engine/CLAUDE.md` and `web/CLAUDE.md`, and the code has the final word. Record a new decision as a dated section at the end of the file it belongs to, rather than rewriting an old one.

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

## Rotating the secret key (2026-10-24)

`DATAROUTE_SECRET_KEY` was one Fernet key, so changing it made every stored connection password and alert URL unreadable at once. Those runs ended `CONFIG_ERROR` until each secret was re-entered.

**Changes:**
- **A key list.** The variable now takes a comma-separated list, built only through `secrets.build_fernet` into `cryptography`'s `MultiFernet`: the first key encrypts and any of them decrypts. One key means what it did, so nothing changes for a deployment that doesn't rotate.
- **A rotation command.** `dataroute-rotate-secrets` re-encrypts the `secrets` table under the first key, 500 rows a batch. `--check` counts what is left without writing.
- **Explicit, not automatic.** Rotation is an explicit command, not scheduler work: an operator needs a definite "nothing left under the old key" before removing it, which a background job hides.

**Why a single list, not a separate "previous key" variable.** The safe procedure has a step where the new key is *decrypt-only*:
1. Deploy `old,new`.
2. Deploy `new,old`.
3. Rotate.
4. Deploy `new`.

A process still holding only the old key can't read a secret written under the new one, so a rolling deploy straight to `new,old` could end a run `CONFIG_ERROR`, which is terminal. A "previous" variable can't express step 1. A list can.

**The guarded update.** Each row is rewritten with an update guarded on the ciphertext the command read. Unguarded, a password re-entered in the UI between the read and the write was put back to the old value. `test_a_secret_re_entered_during_the_rotation_keeps_its_new_value` fails without the guard. On Postgres, `test_secret_rotation_pg.py` checks that the guard compares `bytea` as bytes.

**Keys are validated outside `Settings`.** They are validated by `build_fernet`, once at startup in each process; the error names the key's position, never the key. A failed `Settings` validation printed every input value, secrets included (`input_value={…}`); fixed separately, below.

**Checked live** against the dev stack's 8 stored secrets, following the four steps:
- step 2: an alert channel created through the API, and a run whose source password was still under the old key, which succeeded;
- step 3: `--check` exited 1, the rotation exited 0, and `--check` then showed 9 under the first key;
- step 4: on the new key alone, four connections tested ok and a run succeeded, while the old key alone could read none of the 9.

## Settings errors no longer print the environment (2026-10-24)

Any `Settings` validation error, such as a heartbeat slower than the stale threshold or an out-of-range port, put pydantic's `input_value` in its message.

For a model validator, `input_value` is the whole input, so the crash log entry (`logs.configure_logging`'s excepthook) carried:
- `DATAROUTE_SECRET_KEY`;
- `DATAROUTE_API_SESSION_SECRET`;
- the database URL with its password.

The reproduction was `DATAROUTE_WORKER_HEARTBEAT_SECONDS=9999 DATAROUTE_SECRET_KEY=… dataroute-scheduler`.

`model_config` now sets `hide_input_in_errors`, so the message names the setting and the rule and nothing else.

`ValidationError.errors()` still returns the input. Nothing in the engine logs it for `Settings`; the two `errors()` callers handle request bodies.

`test_a_settings_error_names_the_problem_without_echoing_any_value` formats the exception the way the log does. It covers a model validator, a bound and a parse error, and fails without the setting.

## Renamed to Ferryman (2026-11-09)

- **Asked for:** rename the product from DataRoute to Ferryman, now that the repository belongs to the `ferryman-data` organization (and is renamed `ferryman` once this merges). The decision records and the changelog keep the old name, as written.
- **Renamed:** the Python package (`ferryman`, distribution `ferryman-engine`) and its commands, the settings prefix (`FERRYMAN_`, env-backed secrets `FERRYMAN_SECRET_<NAME>` included), the metrics (`ferryman_*`), the images (`ghcr.io/ferryman-data/ferryman-*`), the Catalog API's `ferryman` field, the alert texts and `User-Agent`, the STS session name, the CDC run's logical-message prefix (written and read within one run, so an old marker in the stream is skipped like any other message), the guide's title and base path, and the compose stack's database, reader login and seed users.
- **No fallback, but no silence either.** The old prefix is never read. A setting left behind would silently take its default: `DATAROUTE_RUN_RETENTION_DAYS` going back to 90 purges older run history for good, and `DATAROUTE_TRUSTED_PROXIES` going back to `127.0.0.1` changes the client address that API keys' `allowed_ips` and the sign-in limit see. So `Settings`, and the migrations (which don't build it), refuse to start while any `DATAROUTE_*` variable is set, naming each one and never its value (`config.refuse_old_names`).
- **Kept, because they are stored outside the control plane:**
  - a rebuild's markers on users' tables: the comments `DataRoute: refilling` and `DataRoute: kept`, SQL Server's extended property `DataRoute` and Delta's metadata key `dataroute`. Renamed, a rebuild in progress at the upgrade would never be refilled;
  - `dr_slot_<id>` replication slots on source databases: renamed, every CDC pipeline would leave its old slot holding WAL and re-snapshot;
  - the `drk_` key prefix, which every issued key carries; the `_dr_` staging columns; the SPA's `dr-theme` and `dr-pipeline-draft` storage keys;
  - the compose SQL Server's `sa` password, which a volume keeps from its first start.
- **Existing compose volumes** keep a database named `dataroute`, since `POSTGRES_DB` acts only on an empty volume; the guide's Running locally page gives the `ALTER DATABASE … RENAME` for keeping one. A production database's name is whatever its URL says, and needs no change.
- **Not checked here:** there was no Docker in the session, so the Postgres, SQL Server and Azurite tests, the end-to-end specs and the screenshots weren't run; the screenshots still show the old name until they are retaken. Whether GitHub redirects the old Pages address and the old `ghcr.io/nathan-sauer/dataroute-*` images was not verified.

## The engine images name their Debian release (2026-11-11)

- **Found in** the project review (#298): the three engine images were `FROM python:3.12-slim`, a tag that follows Debian's current release, while the API and worker install the ODBC driver from Microsoft's repository for Debian 12 (`debian/12/prod bookworm`), hard-coded. When the tag moves to another release the driver comes from a different release's repository, which works until a library it links against differs. I believe the tag has already moved to Debian 13; not verified here (no Docker).
- **Now** `python:3.12-slim-bookworm` in all three, so the base and the repository are the same release whatever `slim` follows. The scheduler has no driver; it shares the others' base layers.
- **Not done, on purpose:** pinning the base images by digest, pinning `msodbcsql18`, and pinning the SQL Server test image to a cumulative update. A digest pin with nothing to move it is an image that never gets its security fixes, which is worse than a floating tag; it belongs with automated updates (#297) and the action pins (#296), as one decision.
- **Not run here.** CI's `images`, `azure-sql` and `e2e` jobs build all three and run the SQL Server suites on the worker image.

## Interval and batch settings are positive, and the stale threshold is twice the heartbeat (2026-11-11)

- **Found in** the project review (#253): `Settings()` accepted `FERRYMAN_SCHEDULER_INTERVAL_SECONDS=-1`, `FERRYMAN_WORKER_POLL_INTERVAL_SECONDS=0`, `FERRYMAN_BATCH_SIZE=0`, and a stale threshold one second above the heartbeat. By trace, not run: a negative scheduler interval raises from `time.sleep` outside the loop's handler, so the scheduler exits after each tick and restarts for good; a poll interval of 0 has an idle worker query the queue in a tight loop.
- **Now** the batch size, both intervals, the heartbeat and the threshold are `gt=0`, and the threshold must be at least twice the heartbeat, so one late beat never re-queues a live run. The process refuses to start otherwise, as it already did for a heartbeat above the threshold.
- **Two processes, one pair.** The worker reads the heartbeat and the scheduler the threshold, and each validates only its own environment: a worker beating every 300 s beside a scheduler with a 120 s threshold both start, and every run over two minutes is reclaimed. Nothing in one process can see the other's setting, so the guide and `CLAUDE.md` now say to set both on both. That is documentation, not a check.
- **An upgrade can refuse to start** where the threshold was set between one and two heartbeats. The defaults (30 and 600) are unaffected.

## A compose file for the published images (2026-11-12)

- **Asked for** by the maintainer: a way to run Ferryman from the packages each release publishes, without building the repository. Until now the guide said the repository ships no production deployment, and the only compose file was the development stack, with a public secret key and passwords.
- **A second file, not a changed one.** `docker-compose.yml` builds the working tree on purpose: development runs unreleased code behind the Vite dev server, and the `e2e` job tests the pull request's own code. `docker-compose.release.yml` pulls the four images at `FERRYMAN_VERSION` and has no `build:`, so it works alone in any directory.
- **No default secrets.** `POSTGRES_PASSWORD`, `FERRYMAN_SECRET_KEY`, `FERRYMAN_API_SESSION_SECRET` and `FERRYMAN_VERSION` are required (`${VAR:?}`): a file that started with a known key would be the development stack again. No version default either: `latest` would upgrade, and migrate, on a pull.
- **Its own project name and network range** (`ferryman-release`, `10.211.89.0/24`), so it shares no containers, no `pgdata` volume and no addresses with the development stack started from the same directory.
- **The migration runs on every `up`,** before the API, the scheduler and the workers, as the guide's upgrade order asks. The seed runs on every `up` too, once `.env` has the four `FERRYMAN_SEED_*` variables, and does nothing without them. It was behind a profile at first, a second command to run by hand; the maintainer's first start, from an IDE that runs `up`, set the variables and got no sign-in. The script never changes an existing account, so running it again is safe, and the guide says to take the passwords out of `.env` afterwards.
- **The API trusts only the web container** by default. A TLS proxy on the host reaches it from the network's gateway, which the operator adds; the gateway isn't trusted by default because, with nothing in front, it is where every client arrives from.
- **The web container restarts with the API** (`depends_on` with `restart: true`; review of #347). nginx resolves `API_UPSTREAM` once, at start, so an API recreated alone, after a changed setting, could come back on another address with nginx still sending to the old one. An upgrade recreated both anyway. This is why the file needs Compose 2.17.
- **Each image service names `platform: linux/amd64`** (2026-11-12, the maintainer's first start, on Apple Silicon): Docker found "no matching manifest for linux/arm64/v8" and pulled nothing, since the images are amd64 only (#306). Named, they run under emulation, as the development stack's SQL Server does. The lines go when the images are published for arm64.
- **`.env.example`** (asked for by the maintainer) lists every variable the file reads, empty, with the command that generates each secret; `.env` is in `.gitignore`. It holds no generated values: a key in the repository is a key everyone has.
- **Left to the operator:** TLS, backups, and any setting beyond the ones it passes. No demo database and no SQL Server sample.
- **Not run.** No Docker where it was written, and CI can't start it meaningfully: it would run the last release, not the change under test. The `workflows` job checks that it parses and resolves (`docker compose config`). A first real start is the maintainer's.
- **Later:** a Helm chart, asked for at the same time and put after this.

## A connector module that failed to import is counted and named (2026-11-12)

- **Found in** the second review pass (#334), by reading; not run. Skipping a module that fails to import is the recorded decision (one broken connector doesn't stop the rest). What followed it was the fault: the process started and reported ready, the catalog no longer listed the connector, and every run of its pipelines ended `KeyError: 'Source connector not found: …'`, retried, with one log entry at startup the only pointer. The optional drivers are imported lazily, so an import-time failure is a defect in an image.
- **Now** the registry keeps each skipped module with its error's first line (`ConnectorRegistry.failed`). A "connector not found" names them, in the run's error and so in its alert, and `ferryman_connector_import_failures` counts them per process.
- **Every skipped module is named,** not the one at fault: a module's name isn't its connector's (`sources.azure_sql` holds `azuresql`), and a module that never loaded can't say what it would have registered.
- **Still FAILED and retried,** not `CONFIG_ERROR`: a worker with a broken image may be replaced by a good one. `/readyz` is unchanged: readiness is the database, and an unready worker with one broken connector would stop the runs of every other.
- **The gauge is set when the registry is first built,** which is on first use, not at startup: the worker builds it as it starts, the API on its first request that needs a connector. Nothing under `scheduler/` builds one, so the scheduler does not report it.
- **Review of #353 (Copilot):** the skipped modules were kept by bare name, and the sources and destinations packages each have a `postgres`, an `azure_sql` and an `azure_blob`: when both of a pair failed, one error replaced the other and the gauge counted one. They are kept as `sources.<module>` and `destinations.<module>`.

## Security headers on the web image and the API (2026-11-14)

- **Found in** the project review (#302): neither the web image nor the API sent a header against framing or content sniffing, and the SPA had no content security policy behind React's escaping. The SPA is a signed-in console that deletes pipelines and destination tables.
- **The session cookie** was checked as the issue asked: `SameSite=Lax`, `HttpOnly` and `Secure` (Starlette's defaults plus `https_only`), now asserted by a test. So a page framed by another site was already signed out there; the headers are the second line, not the first.
- **The web image** sends, on every page and file it serves itself, a 404 included: `Content-Security-Policy` naming only `'self'` for scripts, styles, fonts, images and requests, with `object-src 'none'`, `base-uri 'self'`, `form-action 'self'` and `frame-ancestors 'none'`; `X-Frame-Options: DENY`; `X-Content-Type-Options: nosniff`; `Referrer-Policy: no-referrer`. They live in `web/security-headers.conf`, included in each `location`: nginx drops the server's `add_header`s in a location that has its own, and both have `Cache-Control`.
- **`style-src` has no `'unsafe-inline'`.** React's `style` prop, Recharts and the anchored lists set styles through the DOM, which a policy doesn't gate; the build has no inline `<style>` or script. This was possible only once the fonts stopped coming from Google (#316).
- **The API** sends the three headers that aren't a policy on every answer, from a middleware, so they hold on its own port and through the proxy; the image adds nothing to `/api/`, which would send each twice. It sends no content security policy: `/docs` and `/redoc` load Swagger UI and ReDoc from a CDN with an inline script, and a policy that allowed that would say little. An unhandled exception's 500 comes from outside the middleware and carries none.
- **HSTS** is left to the TLS proxy, and the guide says so: the image speaks http behind it.
- **Not sent:** `Permissions-Policy` and the cross-origin isolation headers. Nothing asked for them; each is a decision of its own.
- **Measured** with the real `nginx-unprivileged:1.28-alpine` image over the built app: the headers are on `/`, a deep link, a file and a missing asset, and absent from `/api/`. In Chromium, with the API's answers stubbed, twelve pages rendered with no policy violation, the pipeline page's two charts and the Data flow lines among them, and an open `Select` still took its place from its `style`.
- **Not run here:** `check-image.sh` itself, which builds the image and needs the network; its new checks were run by hand against that container. CI's `web` job is its first run. The e2e fixture now fails a spec on any policy violation, so CI's `e2e` job checks every page a spec visits.

## Base images are pinned by digest (2026-11-14)

- **From the project review (#298),** and the part of "The engine images name their Debian release" left for when something could move the pins: Dependabot now does (#297).
- **Every `FROM` names its tag and its digest** (`python:3.12-slim-bookworm@sha256:…`): the three engine images, the web image's `node:22-slim` and `nginx-unprivileged:1.28-alpine`, and the tests' `postgres:16.15`. So does the uv image the engine images copy from. The digest is what is pulled; the tag stays for people and for Dependabot, which proposes the new digest when the tag moves. Each is the multi-platform index's digest, read from the registry on 2026-11-14.
- **What it buys:** a release built again from its tag gets the same base, and a base that changes arrives as a pull request with CI, not inside whichever build ran next.
- **The SQL Server test image is `2022-CU28-ubuntu-22.04`,** in `docker-compose.yml` and the test fixture, where it was `2022-latest`. On 2026-11-14 both tags named the same image. A cumulative update is a version tag, so no digest. Nothing moves it: Dependabot doesn't read the fixture, and I am not certain it follows this tag scheme in the compose file. Move it by hand when a suite needs a newer one.
- **Not pinned, on purpose:** `msodbcsql18` and the Debian packages beside it. `apt-get` installs whatever the two repositories hold on the day of the build, so an image is the same twice only by its own digest, which each release's notes list. Pinning one package among unpinned ones adds a build that fails when Microsoft withdraws a version and fixes nothing else. The compose files' `postgres:16-alpine` also stays a tag: an operator who copies the release file should get Postgres 16's current minor, not the one current when the release was cut.
- **Checked here:** the tags and digests against Docker Hub, ghcr.io and mcr.microsoft.com; the CU28 image pulls. Not built here: this machine's Docker can't read ghcr.io's blobs and Docker Hub answered 429. CI's `images`, `azure-sql`, `web`, `engine` and `e2e` jobs build every one of them.

## The web image moves to nginx 1.30 (2026-11-15)

- **The release's scan failed on the web image twice,** for 0.28.0 and 0.28.1: `nginx 1.28.2-r1` under 18 advisories, ten rated high and one critical, each with a fix in a later 1.28.3 package. The other three images passed.
- **`apk upgrade` in the image cannot fix it.** The base installs nginx from nginx.org's packages with a repository it does not keep (`apk add --repositories-file /dev/null -X …` in its Dockerfile), so no later upgrade sees a newer nginx. nginx moves only when the base does.
- **The 1.28 base no longer moves.** Docker Hub shows `nginx-unprivileged:1.28-alpine` last pushed on 2026-02-23, still 1.28.2; nginx's stable line is 1.30, and `1.30-alpine` (also `stable-alpine`) was pushed on 2026-10-19. Dependabot was told to leave nginx's minor alone, so it could not propose this, and a digest update had nothing newer to offer.
- **So the pin is `1.30-alpine` at its digest of 2026-11-15,** and Dependabot's comment names 1.30 as the line chosen. The rule stands: the minor moves by hand. What this shows is the cost of that rule for nginx, whose stable line is replaced about once a year: when the scan fails on nginx and the pinned line has stopped moving, move the line.
- **Not verified here:** this machine's Docker cannot pull the base, so the image was not built or scanned. CI's `web` job builds it and runs `check-image.sh` (the headers, the SPA fallback, `/api`); whether 1.30's own packages pass the scan shows only at the next release.

## A pipeline's SLA counts from when it last became SLA-driven and active (2026-11-19)

- **Found in** the project review (#252), by tracing the code: the SLA check measured the data's age from the last successful run alone. A pipeline with a one-hour SLA paused for a day sent "missed its SLA" within a minute of being resumed, then "within its SLA again" when its first run finished. Enabling one after a long stop, or switching one to `SLA_DRIVEN`, did the same.
- **Chosen with the user:** fix it rather than document it. `pipelines.sla_since` is set when a pipeline begins to be both ACTIVE and SLA_DRIVEN (a resume or an enable from another status, a switch of schedule type), and the age is measured from the later of it and the last successful read. The issue noted the codebase had no pattern for such a stamp; it follows `moved_at`, a plain nullable timestamp set by the API.
- **Set by the process's clock,** as `created_at`'s default is, which is what it is compared with; the SLA check compares with the scheduler's.
- **Pipelines resumed before the upgrade** have none and are measured as before; their next pause and resume sets it.
- **The alert's text** says which it measured from: "no successful run since it was resumed or put on its SLA" when the stamp is the later.
- **Review of #438 (Copilot):** an SLA alert open when the pipeline was paused and resumed between two checks (or moved off `SLA_DRIVEN` and back) was never closed by the pause, and with the SLA counting afresh the next check sent "within its SLA again" with no new run. An alert raised before `sla_since` now closes without a word, as a pause's does.
- **Third review of #438 (Copilot):** the check reads its SLA pipelines once and then checks each, so a resume committed in between left it measuring from before the pause, and it alerted just after the resume. Each alert's guarded update now also requires the row to be as the check read it (ACTIVE, SLA_DRIVEN, the same `sla_since`): an UPDATE's conditions are checked against the row as it is, so no lock is held across the loop, and an alert raised just before a resume is closed without a word by the next check.
