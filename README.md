# DataRoute

DataRoute copies tables between databases on a schedule. You describe a **pipeline** in a web UI: one table from a *source* connection to a *destination* connection, how to read it, how to write it, and when to run. DataRoute runs it, keeps the destination in step, and shows you every run, its counts and its errors.

- **Three ways to read a table:** a full copy, an incremental read past a cursor column, or change data capture (CDC) from the Postgres write-ahead log.
- **Safe to retry.** Delivery is at-least-once, and every write is idempotent on the table's primary key, so a retry never produces duplicate rows.
- **No broker.** The job queue lives in the control-plane Postgres database. There is no Celery, Redis or message broker to run.
- **Multi-tenant** with an app login and two roles, `ADMIN` and `MEMBER`. Connection passwords are stored encrypted (Fernet) and never returned by the API.

## How it works

```
 browser ──► web (React SPA) ──► api (FastAPI) ──┐
                                                 ├──► control-plane Postgres
              scheduler ── queues due runs ──────┤     (tenants, pipelines, runs,
              worker(s) ── claim and execute ────┘      encrypted secrets, the queue)
                  │
                  ├── reads from a source database
                  └── writes to a destination database
```

| Component | What it does | Entry point |
|---|---|---|
| `web/` | The UI: connections, a 3-step pipeline wizard, run monitoring. A queued or running run updates in place, with its current stage, without reloading the page. React 19, TypeScript, Vite. | `npm run dev` |
| `engine/` API | Authentication, connections, pipelines, runs. FastAPI. | `dataroute-api` |
| `engine/` scheduler | Turns schedules and retries into queued runs. | `dataroute-scheduler` |
| `engine/` worker | Claims queued runs and executes them: extract, stage, then merge into the destination. | `dataroute-worker` |
| Control-plane Postgres | DataRoute's own state and its job queue. | |

A run goes `QUEUED → CLAIMED → RUNNING → STAGED → MERGING → SUCCEEDED`. Rows are first written to a staging table; the destination table's data is only changed in the final merge step (its structure is reconciled at the start of the run). A failed run is retried up to the pipeline's retry limit, while a misconfiguration ends as a terminal `CONFIG_ERROR` that is never retried.

Schedules are `FIXED_INTERVAL`, `SLA_DRIVEN` (keep the data no staler than a target) or `MANUAL`. There are no cron expressions.

## Supported sources and destinations

**Sources**

| Connector | Read strategies | Notes |
|---|---|---|
| PostgreSQL | `FULL_LOAD`, `INCREMENTAL`, `CDC` | CDC uses logical replication through the `wal2json` plugin, with one replication slot per pipeline. See the CDC prerequisites below. |
| Azure SQL / SQL Server | `FULL_LOAD`, `INCREMENTAL` | Source only. SQL authentication over TLS. Needs the Microsoft ODBC Driver 17 or 18 for SQL Server (the API and worker images include driver 18). A table with a primary key is read in pages (the connection's "Rows per query", default 10,000), so a long read holds no locks while rows are written; an `INCREMENTAL` run past its watermark is paged only when an index orders the table by the cursor then the primary key (an index on the cursor alone does, on a table clustered on its primary key), and is otherwise read in one query. No CDC. |

**Destinations**

| Connector | Write modes | Delete handling | Notes |
|---|---|---|---|
| PostgreSQL | `APPEND`, `MERGE`, `REPLACE` | `IGNORE`, `HARD_DELETE`, `SOFT_DELETE` | Creates the table if it is missing, adds columns the source gains, and widens compatible column types. Never drops columns. Can also write into a table that already exists. |

PostgreSQL is currently the only destination. The only way to read from SQL Server is through the Azure SQL connector.

### What the options mean

| Option | Values |
|---|---|
| Read strategy | `FULL_LOAD` reads the whole table. `INCREMENTAL` reads rows past a cursor column. `CDC` reads the change stream (and takes a snapshot of existing rows on its first run). |
| Write mode | `APPEND` inserts rows that are not there yet. `MERGE` inserts or updates. `REPLACE` truncates and reloads. |
| Delete handling | `IGNORE` leaves deletes alone. `HARD_DELETE` removes rows. `SOFT_DELETE` stamps `_deleted_at` instead. |

Not every combination is valid, because some assume a complete snapshot that a partial read cannot give. The wizard hides the invalid ones and the API enforces the same rules:

- `REPLACE` requires `FULL_LOAD`.
- `HARD_DELETE` requires `FULL_LOAD` or `CDC`, and never `INCREMENTAL`.
- `SOFT_DELETE` requires `FULL_LOAD` with `MERGE`.
- `CDC` requires `MERGE`.
- Every pipeline needs a primary key, which is the key writes are deduplicated on.

Destination tables carry two columns added by DataRoute: `_extracted_at` (when the row was read) and `_deleted_at` (set by `SOFT_DELETE`, `NULL` for live rows). A source column named like either, or starting with `_dr_`, is rejected.

### Postgres CDC prerequisites

On the source server:

- `wal_level = logical` (changing it needs a restart).
- The `wal2json` output plugin installed.
- From Postgres 16.15, `wal2json` listed in `output_plugin_libraries`.
- A source user with the `REPLICATION` attribute.

The wizard shows this list when you pick CDC, and the pre-flight check verifies it against the live source.

## Running locally

### Everything in Docker (quickest)

You need Docker with Compose.

```bash
docker compose up --build
```

| What | Where |
|---|---|
| Web UI | http://localhost:5180 |
| API | http://localhost:8008 |
| Control-plane database | `localhost:55432` (`postgres` / `pg`, database `dataroute`) |

Sign in with `admin@dataroute.dev` / `password123`, or `member@dataroute.dev` / `member123` to see what a non-admin sees.

A second database, `demo-db`, is seeded with a `src.demo_customers` table so you can build a pipeline right away. Create a connection with host `demo-db`, port `5432`, database `demo`, user `postgres`, password `demo`, and use schema `src` for a source or `dst` for a destination.

A SQL Server, `mssql`, runs beside it on `localhost:11433` with the AdventureWorks2022 sample database, which has several schemas. The first start downloads the backup from GitHub into a volume and restores it, so it needs network access and takes a while, and the image is `linux/amd64` (emulated on Apple Silicon). To read it, create a connection with the Azure SQL connector: server `mssql`, port `1433`, database `AdventureWorks2022`, user `dataroute_reader`, password `Reader_dev1!`, and trust the server certificate. That login is read-only. Leave the schema empty and the pipeline wizard asks which schema to read from; set one and the wizard uses it.

The compose file is for development only: its secret key and passwords are public. DataRoute's own database (`db`) is off limits as a **source**: connectors refuse to read from it. The compose file sets `DATAROUTE_ALLOW_CONTROL_PLANE_DESTINATION=true` for the API and the worker, so a **destination** may write into it, but never into the schema holding DataRoute's own tables. Delete that line from `docker-compose.yml` to restore the default, where destinations are refused too.

### Apps on your machine, database in Docker

Use this for day-to-day development. You need:

- Python 3.12 (pinned in `engine/.python-version`) and [uv](https://docs.astral.sh/uv/). Use `uv`, not `pip`.
- Node 22.
- Docker, for the control-plane database and for most connector tests.

Start the databases and set the environment. The key below is a Fernet key for the encrypted secrets table; generate your own:

```bash
docker compose up -d db

cd engine
uv sync

export DATAROUTE_DB_URL=postgresql://postgres:pg@localhost:55432/dataroute
export DATAROUTE_SECRET_KEY=$(uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
export DATAROUTE_API_SESSION_SECRET=any-private-random-string
export DATAROUTE_API_SESSION_HTTPS_ONLY=false   # plain http locally
```

Create the schema and the first users. The seed script has no default credentials and exits unless all four variables are set:

```bash
uv run alembic upgrade head

DATAROUTE_SEED_EMAIL=admin@example.com DATAROUTE_SEED_PASSWORD=change-me \
DATAROUTE_SEED_MEMBER_EMAIL=member@example.com DATAROUTE_SEED_MEMBER_PASSWORD=change-me-too \
  uv run python scripts/seed.py
```

Run the three engine processes, each in its own terminal with the same environment:

```bash
DATAROUTE_OPS_PORT=9112 uv run dataroute-api      # :8000, metrics on :9112
uv run dataroute-scheduler                        # probes and metrics on :9110
DATAROUTE_OPS_PORT=9111 uv run dataroute-worker   # probes and metrics on :9111
```

Every engine process serves `/metrics` (and the scheduler and worker their health probes) on `DATAROUTE_OPS_PORT`, 9110 by default, so on one machine give each process its own port, or the second fails to start with "Address already in use".

Run the UI:

```bash
cd web
npm ci
npm run dev                  # http://localhost:5173
```

The dev server proxies `/api` to `http://localhost:8000` and strips the prefix, so the browser sees a single origin and session cookies work with no CORS. Set `VITE_API_TARGET` to point it somewhere else.

To build a pipeline you also need a database to read from and one to write to. DataRoute's own database (`db`) is refused as a source, and `demo-db` is not published to your machine, so point connections at your own Postgres instances, or use the full Docker stack above, where `demo-db` is seeded for this.

The Azure SQL connector needs `pyodbc` and a system ODBC driver, which a plain `uv sync` does not install. Add `--extra azuresql` and the Microsoft driver if you need it locally; the Docker images already have both.

### Tests

```bash
cd engine && uv run pytest tests/ -q     # needs Docker for the connector and migration tests
cd web && npm test                       # vitest
cd web && npm run lint && npm run build
```

Without testcontainers installed the connector tests skip locally. With Docker installed but not running they **fail** (a run that quietly skipped 30 tests and passed is worse than one that says so); set `DATAROUTE_ALLOW_SKIP_DOCKER=1` to skip them on purpose. CI sets `DATAROUTE_REQUIRE_DOCKER` and `DATAROUTE_REQUIRE_MSSQL` so that a skip there is a failure. The Azure SQL integration tests also need the ODBC driver; CI runs them inside the worker image (the command is in `CLAUDE.md`).

Changes land through pull requests. Enable the guard that blocks direct pushes to `master` once per clone:

```bash
git config core.hooksPath .githooks
```

## Deployment

**This repository does not ship a production deployment.** `docker-compose.yml` is a development stack with public credentials. What it does give you are the four images (three engine images and the web image) and the rules below.

### What to run

| Piece | Image / command | How many | Notes |
|---|---|---|---|
| Control-plane Postgres | Any Postgres 16 you operate | 1 | Holds all state and the job queue. Back it up. |
| Migrations | `engine/Dockerfile.api` image, `alembic upgrade head` | Once per release | Run it to completion before starting the new API, scheduler and worker. |
| API | `engine/Dockerfile.api`, `dataroute-api` | 1 or more | Listens on `0.0.0.0:8000`, which also serves its health probes (see below). Metrics on port `9110`. |
| Scheduler | `engine/Dockerfile.scheduler`, `dataroute-scheduler` | 1 | Running more is safe: the database prevents a duplicate run being queued. Health probes and metrics on port `9110`. |
| Worker | `engine/Dockerfile.worker`, `dataroute-worker` | 1 or more | Scale out for throughput; workers claim runs through the database. Includes the SQL Server ODBC driver. Health probes and metrics on port `9110`. |
| Web | `web/Dockerfile`, `--target web` (nginx) | 1 or more | Serves the SPA and forwards `/api/*` to the API. Listens on `8080`. See below. |

The images run as an unprivileged user (uid 10001) and start their process directly, so it receives `SIGTERM` itself.

### Configuration

All engine settings are environment variables with the `DATAROUTE_` prefix.

| Variable | Default | Notes |
|---|---|---|
| `DATAROUTE_DB_URL` | `postgresql://localhost/dataroute` | The control-plane database. Needed by every process. |
| `DATAROUTE_API_SESSION_SECRET` | none | **Required by the API**, which refuses to start without it. A private random value; anyone who knows it can forge a session. |
| `DATAROUTE_SECRET_KEY` | none | Fernet key that encrypts stored connection passwords and alert webhook URLs. Set the **same** key on the API, the workers and the scheduler (which sends the alerts), and keep it: stored secrets cannot be decrypted with a different one. Generate one with `uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. |
| `DATAROUTE_API_SESSION_HTTPS_ONLY` | `true` | Marks the session cookie `Secure`. Serve the UI over HTTPS and leave it on; set `false` only for plain-http development. |
| `DATAROUTE_API_SESSION_MAX_AGE_SECONDS` | `43200` | Session lifetime (12 hours). |
| `DATAROUTE_API_KEY_RATE_LIMIT` | `600` | Requests one API key may make a minute, counted by each API process (so N replicas allow up to N times this). `0` turns the limit off. |
| `DATAROUTE_ALLOW_CONTROL_PLANE_DESTINATION` | `false` | Lets *destination* connections use the control-plane server. Sources are always refused, and so is the schema holding DataRoute's own tables. Set it on the API and the workers alike. |
| `DATAROUTE_WORKER_ID` | the hostname | Identifies a worker. Give each worker process its own. |
| `DATAROUTE_BATCH_SIZE` | `1000` | Records per staging batch. |
| `DATAROUTE_WORKER_POLL_INTERVAL_SECONDS` | `5` | How often an idle worker looks for work. |
| `DATAROUTE_SCHEDULER_INTERVAL_SECONDS` | `10` | How often the scheduler ticks. |
| `DATAROUTE_STALE_CLAIM_THRESHOLD_SECONDS` | `600` | A run whose worker stops heartbeating for this long is re-queued. |
| `DATAROUTE_WORKER_HEARTBEAT_SECONDS` | `30` | Must be positive and below the stale threshold, or the process refuses to start. |
| `DATAROUTE_RUN_TIMEOUT_SECONDS` | `86400` | How long one run may take (24 hours). A run past it is stopped and recorded FAILED, and retried like any failure. A pipeline can set its own limit (wizard Schedule step, or Edit), which wins. The API reads it too, to name the default in the UI, so set it on the API and the workers alike. |
| `DATAROUTE_RUN_RETENTION_DAYS` | `90` | Days of run history, and of sent alerts, the scheduler keeps; `0` keeps everything. A pipeline's latest run, and the run holding its incremental watermark or CDC position, are kept whatever their age. The record totals then count only the runs kept, and say from when. |
| `DATAROUTE_AUDIT_RETENTION_DAYS` | `0` | Days of audit log the scheduler keeps; `0`, the default, keeps it all. |
| `DATAROUTE_PUBLIC_URL` | none | Where people open the web app (`https://dataroute.example.com`). Alerts then link to their pipeline; unset, they carry no link. Read by the scheduler. |
| `DATAROUTE_LOG_FORMAT` | `text` | `json` writes one JSON object per log line, for a log collector; the images set it. `text` is for a terminal. |
| `DATAROUTE_OPS_PORT` | `9110` | Where every engine process serves `/metrics`, and the scheduler and the worker `/livez` and `/readyz`. Keep it internal; the API serves its probes on its own port instead. |

### Steps

1. Provision Postgres and set `DATAROUTE_DB_URL` for every process.
2. Generate `DATAROUTE_SECRET_KEY` and `DATAROUTE_API_SESSION_SECRET` and store them in your secret manager.
3. Run `alembic upgrade head` from the API image.
4. Create the first users with `python scripts/seed.py` from the API image, passing the four `DATAROUTE_SEED_*` variables shown above. It creates one tenant, an admin and a member, and is safe to run again. Do not set `DATAROUTE_DEMO_DB_URL` outside development.
5. Start the API, the scheduler and at least one worker.
6. Build and run the web image, and put TLS in front of it.

### Health probes

Every engine process answers two probes. Both return `200` or `503`, and neither needs a session.

| Process | Port | Liveness | Readiness |
|---|---|---|---|
| API | `8000` | `GET /livez`: the server is answering requests. | `GET /readyz`: a `SELECT 1` on the control-plane database succeeds. |
| Scheduler | `DATAROUTE_OPS_PORT` (`9110`) | `GET /livez`: the scheduler has ticked within `DATAROUTE_STALE_CLAIM_THRESHOLD_SECONDS`. | `GET /readyz`: the same database check. |
| Worker | `DATAROUTE_OPS_PORT` (`9110`) | `GET /livez`: the worker's loop, or the heartbeat of the run it is executing, has moved within `DATAROUTE_STALE_CLAIM_THRESHOLD_SECONDS`. | `GET /readyz`: the same database check. |

**Liveness never touches the database.** A database outage makes every process unready but keeps it live, so the orchestrator waits for the database instead of restarting every pod, which would fix nothing. A failed loop iteration or a failed heartbeat still counts as progress.

**Readiness gates rollouts,** not traffic, for the scheduler and the worker: nothing routes requests to them.

**What liveness cannot see.** A run that hangs inside a source or destination call keeps its heartbeat beating, so the worker stays live and the run stays claimed. Liveness catches a wedged process, not a stuck run.

The API's probes are on its public port, and the web image forwards `/api/*`, so `/api/livez` and `/api/readyz` are reachable from outside. They reveal only whether the API can reach its database. The ops port has nothing behind the web image and should not be exposed.

On Kubernetes, point `livenessProbe` and `readinessProbe` at these paths. The liveness window is already ten minutes by default (the stale-claim threshold), so a short probe period with a `failureThreshold` of 3 is enough. Give the readiness probe a `timeoutSeconds` of at least 5: the database check waits up to 3 seconds to connect before answering 503, and Kubernetes' default of 1 second would count a slow answer as a failure before it arrives. The images also define a Docker `HEALTHCHECK` on `/livez`.

### Metrics

Every engine process serves Prometheus metrics at `GET /metrics` on `DATAROUTE_OPS_PORT` (9110), in the text format or OpenMetrics, whichever the scraper asks for. Scrape all of them. The port is internal: the API's metrics are deliberately not on port 8000, which the web image exposes under `/api`.

No metric carries a pipeline or tenant label: series would grow with every customer, and which pipeline is failing is the product's question (runs, statuses and errors are in the UI), not the metrics backend's.

The database is the record of every run, its status and its row counts; the UI and the API read it. `dataroute_rows_total` and the run counters are the same events added up for operators, and they lose increments when a process restarts or dies between scrapes. When the two disagree, the database is right. For per-pipeline charts in Grafana, query `pipeline_runs` through a Postgres data source rather than adding labels here.

| Metric | Type | From | What it says |
|---|---|---|---|
| `dataroute_runs_finished_total{outcome}` | counter | worker | Runs a worker stopped executing: `succeeded`, `failed`, `config_error`, `cancelled`, `timed_out` (stopped at its time limit), `handed_back` (a graceful stop returned it to the queue) or `claim_lost` (cancelled, or re-queued under it). |
| `dataroute_run_duration_seconds{outcome}` | histogram | worker | Time a worker spent on a run, claim to finish. |
| `dataroute_rows_total{kind}` | counter | worker | Rows moved by successful runs: `extracted`, `inserted`, `updated`, `deleted` (the last three only where the destination can tell). |
| `dataroute_worker_busy` | gauge | worker | 1 while executing a run. Averaged over workers, it is utilisation. |
| `dataroute_worker_loop_errors_total` | counter | worker | Claiming or bookkeeping that raised, apart from runs' own failures. |
| `dataroute_heartbeat_failures_total` | counter | worker | Claim heartbeats that could not reach the database. Enough in a row and the sweep re-queues a live run. |
| `dataroute_runs_active{status}` | gauge | scheduler | Runs in each active status (`QUEUED` … `MERGING`), across every tenant, as of the last tick. |
| `dataroute_oldest_queued_run_age_seconds` | gauge | scheduler | How long the oldest run a worker could claim has waited; a retry still in its backoff doesn't count. |
| `dataroute_runs_enqueued_total{kind}` | counter | scheduler | Runs queued, `scheduled` or `retry`. |
| `dataroute_stale_claims_reclaimed_total` | counter | scheduler | Runs taken back from a worker that stopped heartbeating. |
| `dataroute_scheduler_tick_duration_seconds` | histogram | scheduler | Time per tick. |
| `dataroute_scheduler_tick_errors_total` | counter | scheduler | Ticks that raised. |
| `dataroute_history_purged_total{table}` | counter | scheduler | Rows deleted under the retention settings: `pipeline_runs`, `audit_events` or `alert_deliveries`. |
| `dataroute_alerts_sent_total{outcome}` | counter | scheduler | Alert deliveries attempted: `sent`, `retry` (tried again later) or `failed` (given up). |
| `dataroute_alerts_pending` | gauge | scheduler | Alert deliveries waiting to be sent or retried, across every tenant, as of the last tick. |
| `dataroute_oldest_pending_alert_age_seconds` | gauge | scheduler | How long the oldest pending alert delivery has waited. |
| `dataroute_scheduler_last_tick_timestamp_seconds` | gauge | scheduler | When the last tick finished without raising. |
| `dataroute_http_requests_total{method,route,status}` | counter | API | Requests by route template (`/pipelines/{pipeline_id}`), never the raw path. `route="unmatched"` is a request no route took, including the CSRF check's refusals. |
| `dataroute_http_request_duration_seconds{method,route}` | histogram | API | Request time by route template. |
| `dataroute_api_key_auth_total{outcome}` | counter | API | Requests that presented an API key: `ok`, `unknown` (no such key, or revoked), `expired` or `throttled` (over `DATAROUTE_API_KEY_RATE_LIMIT`). A climbing `expired` is usually a CI job whose key needs replacing. |

Each process also exports the client library's standard metrics: `process_resident_memory_bytes`, `process_cpu_seconds_total`, `process_open_fds` against `process_max_fds`, `process_start_time_seconds`, `python_gc_*` and `python_info`. With one process per container, they are close to each pod's own memory and CPU.

They describe the process, not its container. Memory against the container's limit, CPU throttling, restarts and OOM kills are only visible to the platform: on Kubernetes, the kubelet's cAdvisor metrics and kube-state-metrics, which DataRoute neither ships nor needs. An OOM kill shows up there as a restart, with nothing in DataRoute's own log; the run it was executing is re-queued by the stale-claim sweep and counts as an attempt.

The two queue gauges are read from the database by every scheduler replica, so they agree: aggregate them with `max`, never `sum`. Every other metric is per process; sum across pods.

Starting points for alerts, based on general practice rather than measured thresholds for this system:

- Workers falling behind: `max(dataroute_oldest_queued_run_age_seconds) > 600`.
- Runs failing: `sum(rate(dataroute_runs_finished_total{outcome=~"failed|config_error"}[15m])) > 0`. The UI says which pipeline.
- Scheduler stopped: `time() - max(dataroute_scheduler_last_tick_timestamp_seconds) > 300`.
- Workers reclaimed: `increase(dataroute_stale_claims_reclaimed_total[1h]) > 0` means workers are dying mid-run (OOM, eviction).
- Alerts not getting through: `max(dataroute_oldest_pending_alert_age_seconds) > 1800` (a channel is refusing or rate-limiting them).

### Logs

Every engine process writes its log to stderr. With `DATAROUTE_LOG_FORMAT=json`, which the images set, each line is one JSON object:

```json
{"timestamp": "2026-10-24T02:21:40.112+00:00", "level": "WARNING", "logger": "dataroute.worker.executor", "message": "...", "worker_id": "worker-7d9f", "run_id": "…", "pipeline_id": "…"}
```

A worker's lines carry `worker_id`, and while it executes a run, `run_id` and `pipeline_id`, including the lines its heartbeat thread writes. A worker logs each run's start and how it finished, with a failed run's traceback. A traceback goes in one `exception` field, not across lines, and so does a crash. The API's own lines and uvicorn's access log go through the same formatter. In `text` format the same ids follow the message in brackets.

### Serving the web app

Build the production image from `web/` with `docker build --target web -t dataroute-web .` (the default target is the Vite dev server). It runs nginx as an unprivileged user on port `8080` and does what the SPA needs:

- `/api/*` goes to the API **with the `/api` prefix stripped**, since the API's routes are unprefixed. Set `API_UPSTREAM` to the API's address (default `http://api:8000`). nginx resolves it when it starts, so the API's name must resolve then.
- Every other path serves `index.html`, so a refresh on a client-side route such as `/pipelines/new` works. A missing file under `/assets/` is a 404 rather than `index.html`.

The SPA and the API share one origin through this proxy (no CORS is configured), so the UI must be reached through it. Terminate TLS in front of the image: the session cookie is `Secure` by default, so the UI needs HTTPS. If you use your own proxy instead, give it the same two rules, and never proxy bare paths such as `/pipelines` to the API, which would shadow the SPA's own routes.

`web/check-image.sh` builds the image and checks these behaviours against a stub API; CI runs it.

### Operating notes

- **Shutdown.** Give workers a stop grace period of at least two minutes. On `SIGTERM` a worker hands an extracting run back to the queue without spending a retry; a merge already under way is allowed to finish.
- **Run time limit.** A run that takes longer than its limit (the pipeline's own, else `DATAROUTE_RUN_TIMEOUT_SECONDS`, 24 hours by default) is stopped: it is recorded FAILED with "The run exceeded its time limit of …", retried like any failure, and its pipeline is free at once. The database call it was blocked in is cancelled (Postgres and SQL Server both), which rolls back an unfinished merge. The limit is checked on every heartbeat, so it can fire up to `DATAROUTE_WORKER_HEARTBEAT_SECONDS` late. If the cancel can't reach the server (a dead network path), the worker stops reporting progress and its liveness probe fails after the stale-claim threshold, so the orchestrator restarts it. A CDC drain is not cancelled; it has its own 15-minute bound.
- **Alerts.** Under **Alerts** (`alerts:*` permissions; admins only by default), a tenant adds webhook channels. Every channel hears when a pipeline's run **fails for good** (a configuration error, or a failure with no retry left, or on a paused or disabled pipeline), when it **recovers**, and when an SLA_DRIVEN pipeline's data is older than its SLA (plus a grace of 5%, at least a minute) and when it is fresh again, and two weeks before an API key expires. A pipeline that keeps failing alerts once, until it recovers. The alert carries only the error's last line, never the traceback, which can hold row values. Two formats: **Slack** posts `{"text": …}`, which Slack and Mattermost incoming webhooks accept; **JSON** posts the whole event for a receiver of your own (Teams workflows need one). URLs must be `https://`, are refused if they resolve to a link-local address or DataRoute's own database server, are checked again before every send, and redirects are not followed. The scheduler sends them from its own thread, retrying a timeout, an HTTP 408, 429 or 5xx with backoff for about an hour; any other answer fails at once. A `Retry-After` on a 429 or 503 is honoured, and holds back every alert queued for that channel without spending their attempts, so an outage that alerts many pipelines at once doesn't burn through them. Alerts reach a channel in order for each pipeline: a recovery waits behind its failure. Every attempt is listed on the page.
  Known limits: delivery is at least once (a scheduler that dies after a receiver accepted an alert, before recording it, sends it again); a pipeline that fails and misses its SLA alerts for each; a failed run that still had a retry, followed by a pause, a disable or a cancelled retry, never becomes an alert, since nothing fails again; and nothing alerts if the scheduler itself is down: alert on `dataroute_scheduler_last_tick_timestamp_seconds` in Prometheus for that.
- **History retention.** The scheduler deletes runs older than `DATAROUTE_RUN_RETENTION_DAYS` (90 by default) and, only if you set `DATAROUTE_AUDIT_RETENTION_DAYS`, audit events older than that. It works in batches of 1,000 a tick, then checks again hourly once caught up. Measured on Postgres at 3 million runs over 1,000 pipelines: about 36 ms a batch (99th percentile 71 ms), so a backlog of 2.2 million old runs, as when retention is first switched on over a year of history, drains in about six hours of ticks without holding up scheduling. Postgres doesn't shrink the table after a purge; autovacuum frees the space for new rows, and only a `VACUUM FULL` (which locks the table) gives it back to the disk. Never deleted: an active run, each pipeline's latest run (the schedule, retries and "Last run" read it), and its latest run holding a checkpoint, which the next incremental or CDC run resumes from; deleting that one would make the next run a full reload or a re-snapshot. Overview's and pipeline detail's record totals, the run charts and the run history cover only what is kept.
- **Control-plane connections are bounded.** Every process connects to its database with a 10-second connect timeout, a 30-second `tcp_user_timeout` and TCP keepalives, so a connection whose server has gone (a failover, a dropped network path) errors in about 30 seconds instead of blocking for minutes. These bound a dead connection, not a long query.
- **Network reach.** The API and workers must be able to reach your source and destination databases. Link-local addresses (cloud metadata) are always refused.
- **CDC and replication slots.** Each CDC pipeline holds a replication slot on its source database, so WAL is retained until runs consume it. Deleting a pipeline drops its slot when it can; if the last CDC pipeline on a database is removed, check for a leftover `dr_slot_*` slot and drop it with `pg_drop_replication_slot`.
- **API keys.** Under **API keys** (`api_keys:*` permissions; admins only by default), a tenant creates keys for scripts and CI. A key belongs to the tenant, not to the person who made it, so it keeps working after they leave. It holds the permissions it was given at creation (never more than its creator held, and never any to manage users, roles or keys, so a leaked key can't leave access behind), and they can't be changed: make a new key and revoke the old one. Every key expires, after 1 to 365 days (90 by default); two weeks before, the scheduler tells every alert channel once (a key made to last two weeks or less is meant to be short and never warns), and the page marks it. Each key may make `DATAROUTE_API_KEY_RATE_LIMIT` requests a minute (600 by default); past that it gets `429` with `Retry-After`. The limit is there to stop a runaway script, not to contain a leaked key, and it is counted by each API process, so N replicas allow up to N times it and a restart clears the count. Send the key as a header:

  ```bash
  curl -H "Authorization: Bearer drk_…" https://dataroute.example.com/api/pipelines
  curl -X POST -H "Authorization: Bearer drk_…" https://dataroute.example.com/api/pipelines/<id>/runs
  ```

  The key is shown once, when it is created; DataRoute stores only its SHA-256. A request carrying an `Authorization` header is judged by the key alone (a session cookie is ignored) and needs no `X-Requested-With` header. What a key does is in the audit log under "API key <name>". Revoking takes effect at once. Keys start with `drk_`, so a secret scanner can be given that pattern. Redact the `Authorization` header in any reverse proxy or APM that logs request headers; DataRoute never logs it.
  Known limits: the rate limit is per API process, one number for every key; a tenant with no alert channel sees an expiring key only on the page; there is no IP allowlist; and a key holding `connections:use` reaches through every connection of the tenant, as a user does.
- **Login throttling is per process.** Each API replica keeps its own failure counts, a restart resets them, and behind a proxy the client address is the proxy's unless the API server is configured to trust forwarded headers.
- **Sign-in is app login only** for now. OAuth/SSO is not implemented.

## Repository layout

| Path | Contents |
|---|---|
| `engine/` | The Python package (`src/dataroute/`), tests, Alembic migrations, the three Dockerfiles. |
| `web/` | The React SPA. |
| `docs/superpowers/specs/` | Design documents for individual features. |

| `CLAUDE.md` | Detailed engineering notes: invariants, conventions and the reasoning behind them. Read it before changing the engine. |
