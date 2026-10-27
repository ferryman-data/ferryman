# DataRoute

DataRoute copies tables between databases on a schedule. You describe a **pipeline** in a web UI: one table from a *source* connection to a *destination* connection, how to read it, how to write it, and when to run. DataRoute runs it, keeps the destination in step, and shows you every run, its counts and its errors.

- **Three ways to read a table:** a full copy, an incremental read past a cursor column, or change data capture (CDC) from the Postgres write-ahead log or a Delta table's change data feed.
- **Safe to retry.** Delivery is at-least-once, and every write is idempotent on the table's primary key, so a retry never produces duplicate rows.
- **No broker.** The job queue lives in the control-plane Postgres database. There is no Celery, Redis or message broker to run.
- **Watched.** Runs update live in the UI, failures and missed SLAs go to Slack or any webhook, and every process exports Prometheus metrics.
- **One organisation, with access control.** Permissions through built-in and custom roles, an audit log, and API keys for automation. Connection passwords and webhook URLs are stored encrypted (Fernet) and never returned by the API.

**Contents:** [How it works](#how-it-works) · [Connectors](#connectors) · [Using DataRoute](#using-dataroute) · [Running locally](#running-locally) · [Deployment](#deployment) · [Operating notes](#operating-notes) · [Known limits](#known-limits) · [Repository layout](#repository-layout)

## How it works

```
 browser ──► web (React SPA) ──► api (FastAPI) ──┐
 scripts, CI ── API key ────────►                ├──► control-plane Postgres
              scheduler ── queues due runs ──────┤     (tenants, pipelines, runs,
              worker(s) ── claim and execute ────┘      encrypted secrets, the queue)
                  │
                  ├── reads from a source database
                  └── writes to a destination database
```

| Component | What it does | Entry point |
|---|---|---|
| `web/` | The UI: connections, the pipeline wizard, pipeline and run monitoring, alerts, users, roles, API keys and the audit log. React 19, TypeScript, Vite. | `npm run dev` |
| `engine/` API | Everything the UI does, over HTTP. FastAPI. | `dataroute-api` |
| `engine/` scheduler | Turns schedules and retries into queued runs, checks SLAs, sends alerts, purges old history. | `dataroute-scheduler` |
| `engine/` worker | Claims queued runs and executes them: extract, stage, then merge into the destination. | `dataroute-worker` |
| Control-plane Postgres | DataRoute's own state and its job queue. | |

A run goes `QUEUED → CLAIMED → RUNNING → STAGED → MERGING → SUCCEEDED`. Rows are first written to a staging table; the destination table's data changes only in the final merge (its structure is reconciled at the start of the run). A failed run is retried up to 3 times, after 1, 2 and then 4 minutes; a misconfiguration ends as `CONFIG_ERROR` and is never retried.

Schedules are `FIXED_INTERVAL` (every N), `SLA_DRIVEN` (keep the data no staler than a target) or `MANUAL`. There are no cron expressions.

## Connectors

### Sources

| Connector | Read strategies | Notes |
|---|---|---|
| PostgreSQL | `FULL_LOAD`, `INCREMENTAL`, `CDC` | CDC uses logical replication through the `wal2json` plugin, with one replication slot per pipeline. See [CDC prerequisites](#postgres-cdc-prerequisites). Signs in with a password or an Azure or AWS [cloud credential](docs/cloud-sign-in.md). |
| SQL Server / Azure SQL | `FULL_LOAD`, `INCREMENTAL` | Source only; no CDC. SQL authentication over TLS, or an Azure [cloud credential](docs/cloud-sign-in.md) (Microsoft Entra). Needs the Microsoft ODBC Driver 17 or 18 for SQL Server (the API and worker images include 18). A table with a primary key is read in pages (the connection's "Rows per query", 10,000 by default), so a long read holds no locks while rows are written. An `INCREMENTAL` run past its watermark is paged only when an index orders the table by the cursor then the primary key (an index on the cursor alone does, on a table clustered on its primary key); otherwise it is read in one query. |
| Azure Blob Storage | `FULL_LOAD`, `INCREMENTAL`, `CDC` (Delta tables) | Source only. Reads a folder of CSV, Parquet, JSON Lines or JSON files (`.csv`, `.parquet`, `.jsonl`/`.ndjson` with an object per line, `.json` with one object per file, up to 64 MiB; subfolders included, names starting `_` or `.` skipped), or a Delta table, from a container; each folder is a stream, and `*` is the whole container, its top and every folder (for a dated layout such as `2026/05/04/`). A folder above a Delta table reads around it, never the table's files. The pipeline, not the connection, picks the file format (prefilled with the one most of the folder's files have; files of other formats are left out), which files by name (**File names containing**, matching case on the file's own name: one pipeline per kind of file when a folder mixes them) and, for CSV, the delimiter (comma, semicolon, tab, pipe or another single character), whether the first row names the columns (else `column_1`, `column_2`, …), the quote character (double, single or none) and the encoding (UTF-8, UTF-16, Latin-1 or Windows-1252). They are fixed once the pipeline exists. Quoting is optional per field, but read strictly: a field that opens with the quote character without being properly quoted (`'90s` under single quotes) fails the run as a configuration error naming the file and line, rather than merging rows. Signs in with a SAS token (Read and List), an Azure [cloud credential](docs/cloud-sign-in.md) with Storage Blob Data Reader, or anonymously for a container whose public access level is Container. Files are read one after another over one kept-open connection; a request that can't connect, loses its connection, or meets Storage's busy or server errors (408, 429, 5xx) is tried up to five more times over about 30 seconds, or after Storage's `Retry-After`, while a refusal (403, a missing container) fails at once. Every row gets `_file`, `_file_row` and `_file_modified_at`; `INCREMENTAL` follows `_file_modified_at` only: it reads the files changed since the last run, a changed file again whole, and files changed in the last 60 seconds wait for the next run. Columns and types come from the folder's 20 newest files: CSV columns are text with an empty field read as NULL; JSON Lines and JSON types follow the values (numbers exactly, nested values as `jsonb`), or, with **Columns: The whole object**, each object lands whole in one `jsonb` column, `payload`, whatever fields it has (key it by `_file` for `.json`, `_file` and `_file_row` for JSON Lines); Parquet's are its own. There is no primary key to take: pick one (`_file`, `_file_row` identifies a row by its place). **A Delta table** (a folder with a `_delta_log`) is read as the table, never as its Parquet files: its current rows, deletion vectors and column mapping included, its columns and types from the table's schema, and `_delta_version` (the table version read) in place of the file columns. Its partition folders aren't offered. `INCREMENTAL` on a Delta table follows a column of the table, as on Postgres: any integer, decimal, float, text, date or timestamp column (such as `updated_at`), read from the last run's highest value on (`>=`, or `>` under `APPEND`), plus the rows where it is NULL. Files whose statistics rule a run's range out aren't opened. It needs a column the table's writers keep up to date, and deletes reach the destination only under `FULL_LOAD` with `HARD_DELETE` or `SOFT_DELETE`. `CDC` reads a Delta table's change data feed: the first run reads the table whole and records its version, and each later run reads the changes after that version, deletes included. See [Delta CDC prerequisites](#delta-cdc-prerequisites). |

### Destinations

| Connector | Write modes | Delete handling | Notes |
|---|---|---|---|
| PostgreSQL | `APPEND`, `MERGE`, `REPLACE` | `IGNORE`, `HARD_DELETE`, `SOFT_DELETE` | Creates the table if it is missing, adds columns the source gains and widens compatible column types; never drops columns. Can write into a table that already exists. Names are limited to Postgres's 63 bytes, so a longer source table name needs a destination table name of its own. Signs in with a password or an Azure or AWS [cloud credential](docs/cloud-sign-in.md). |

PostgreSQL is the only destination for now.

### What the options mean

| Option | Values |
|---|---|
| Read strategy | `FULL_LOAD` reads the whole table. `INCREMENTAL` reads rows past a cursor column. `CDC` reads the change stream (Postgres) or change data feed (a Delta table), and on its first run takes a snapshot of the rows already there. |
| Write mode | `APPEND` inserts rows that are not there yet. `MERGE` inserts or updates. `REPLACE` truncates and reloads. |
| Delete handling | `IGNORE` leaves deletes alone. `HARD_DELETE` removes rows. `SOFT_DELETE` stamps `_deleted_at` instead. |

Some combinations assume a complete snapshot that a partial read can't give, so they are not allowed. The wizard hides them and the API refuses them:

- `REPLACE` requires `FULL_LOAD`.
- `HARD_DELETE` requires `FULL_LOAD` or `CDC`, never `INCREMENTAL`.
- `SOFT_DELETE` requires `FULL_LOAD` with `MERGE`.
- `CDC` requires `MERGE`.
- Every pipeline needs a primary key: writes are deduplicated on it. The source table's own primary key is used when it has one.

Destination tables carry two columns added by DataRoute: `_extracted_at` (when the row was read) and `_deleted_at` (set by `SOFT_DELETE`; `NULL` for live rows, so filter on `_deleted_at IS NULL` downstream). A source column with either name, or starting with `_dr_`, is refused.

### Postgres CDC prerequisites

On the source server:

- `wal_level = logical` (changing it needs a restart).
- The `wal2json` output plugin installed.
- From Postgres 16.15, `wal2json` listed in `output_plugin_libraries`.
- A source user with the `REPLICATION` attribute.

The wizard shows this list when you pick CDC, and its pre-flight check verifies it against the live source.

### Delta CDC prerequisites

On the Delta table in Blob Storage:

- Its change data feed on: `delta.enableChangeDataFeed = true`.
- No deletion vectors. deltalake 1.6.6 crashes reading a deletion-vector delete's changes from a file of several row groups ([delta-io/delta-rs#4948](https://github.com/delta-io/delta-rs/issues/4948), fixed but not yet released), and reports the wrong rows when a file with a deletion vector is removed or restored ([delta-io/delta-rs#4946](https://github.com/delta-io/delta-rs/issues/4946), open). Read such a table with `FULL_LOAD` (with `HARD_DELETE` for deletes) or `INCREMENTAL` until a release fixes both.
- No column mapping: deltalake can't read a column-mapped table's change data feed.

Pre-flight checks these, and every run checks them again, so a table that turns deletion vectors on fails its next run as a configuration error rather than reading wrong rows. A run whose changes can't be read reads the table whole and deletes, under `HARD_DELETE`, the rows it no longer has, as a Postgres CDC pipeline re-snapshots: no run yet, the feed turned off for part of the range, the log or change files vacuumed, or a table replaced by one with fewer versions. A run holds the changes since the last one in memory, as Arrow, before writing them.

## Using DataRoute

The sidebar shows only the sections your role lets you see.

### Connections

A connection is one database, as a **source** (read from) or a **destination** (written to). Pick the role and the connector, fill in its settings, and use **Test** to check it can connect. Passwords are stored encrypted and never shown again; once you change any other setting of a saved connection, its password has to be entered again, so nobody can point stored credentials at another server.

Leave a connection's schema empty to choose one per pipeline in the wizard, or set it to fix every pipeline on that connection to it. DataRoute refuses to read from its own database, and to connect to link-local addresses (cloud metadata).

**Access** limits who can use a connection's credentials. By default everyone who may use connections can; restrict it and only admins and the roles you tick can test it, browse its schemas and tables, edit or delete it, build a pipeline on it, change a pipeline's behaviour on it, or drop its destination table when deleting a pipeline. Everyone still sees it in the list, marked **Restricted**, and in the wizard it is shown but can't be picked. Existing pipelines on it can still be viewed, run, paused and restarted by whoever may operate pipelines: running a pipeline does only what was configured.

### Pipelines

**New pipeline** opens a three-step wizard, which keeps your choices if you reload or step away:

1. **Route:** the source connection, schema and table, and where it lands: the destination schema (which you can create from here) and table. Tables that already have a pipeline are shown but can't be picked.
2. **Behavior:** read strategy, write mode, delete handling, the primary key and, for `INCREMENTAL`, the cursor column. Only valid combinations are offered.
3. **Schedule & review:** the schedule, a time limit for each run (24 hours unless you set one) and a summary. A pre-flight check connects to the source and runs the checks the first run would.

A pipeline's page shows where it reads and writes, its settings, row totals, when it runs next, charts of its last 30 successful runs and its run history. Its actions:

| Action | What it does |
|---|---|
| Run now | Queues a run at once, whatever the schedule. |
| Pause / Resume | Stops or restarts the schedule. A paused pipeline can still be run by hand. |
| Disable / Enable | A hard stop: no schedule, no manual runs, and a run already queued is cancelled when a worker picks it up. |
| Restart from… | `INCREMENTAL` and `CDC` only. The next run reads from the beginning (a `CDC` pipeline takes a new snapshot), or, for `INCREMENTAL`, from the watermark a past successful run left, instead of where the last run stopped; optionally it runs at once. Shown on the page until a run succeeds, and can be cancelled until then. Rows already in the destination are matched on the primary key, so nothing is duplicated; nothing is emptied first. Not while a run is in progress. |
| Edit | Name, description, behaviour, key, cursor, schedule and time limit. The source table and the destination can't be changed, behaviour can't change while a run is in progress, and the read strategy and cursor column can't change while a restart from a past run is pending. |
| Delete | Removes the pipeline and its history; optionally drops the destination table too. |

### Runs

**Runs** lists every run, newest first, filterable by pipeline and status. A run in progress shows its stage and a live count of rows read. A failed run leads with its error and says whether another attempt is coming; the full traceback is one click away. A run can be cancelled while it is queued or running (a merge already under way still commits). A `CONFIG_ERROR` means the pipeline or a connection needs fixing; it is never retried.

### Alerts

Under **Alerts** an admin adds webhook channels. Every enabled channel hears:

- a pipeline whose run **failed for good**: a configuration error, a failure with no retry left, or any failure on a paused or disabled pipeline;
- that pipeline **recovering**, at its next successful run;
- an `SLA_DRIVEN` pipeline whose data is older than its SLA (plus a grace of 5%, at least a minute), and its being fresh again;
- an **API key** two weeks from expiring.

A pipeline that keeps failing alerts once, until it recovers. An alert carries only the last line of the error, never the traceback, which can hold row values, and links to the pipeline when `DATAROUTE_PUBLIC_URL` is set.

Two formats: **Slack** posts `{"text": …}`, which Slack and Mattermost incoming webhooks accept; **JSON** posts the whole event, for a receiver of your own (Microsoft Teams workflows need one). URLs must be `https://`, may not resolve to a link-local address or DataRoute's own database server (checked again before every send, and the send goes to the address checked), and redirects are not followed. **Send test** posts a test alert at once.

The scheduler sends alerts in order for each pipeline (a recovery waits behind its failure). It retries a timeout, HTTP 408, 429 or 5xx with backoff for about an hour, and gives up at once on any other answer. A `Retry-After` on a 429 or 503 holds back every alert queued for that channel without spending their attempts. Every attempt is listed on the page.

### Organisation

A deployment is one organisation: everyone who signs in works in it, and every connection, pipeline, role, alert channel and API key belongs to it. Its name shows in the sidebar; an admin renames it under **Organisation**. There is nothing to create or switch between: separate companies or teams that must not see each other's work run separate deployments.

**Cloud credentials** are the organisation's sign-ins to Azure and AWS, set up once under **Organisation** for connections to sign in with instead of a database password. A Postgres, Azure SQL or Azure Blob Storage connection can sign in with one (**Sign in with: Cloud credential**): Azure Database for PostgreSQL, Azure SQL and Blob Storage through Microsoft Entra, and RDS or Aurora PostgreSQL through IAM database authentication. Setting up each cloud, and checking it end to end, is in [docs/cloud-sign-in.md](docs/cloud-sign-in.md).

- **Azure:** a Microsoft Entra service principal, as its directory (tenant) ID or domain, the app registration's client ID, and a client secret.
- **AWS:** an IAM access key ID and secret access key, a region, and optionally a role to assume.
- The secret is stored encrypted like a connection's password and never shown again. Changing the client or access key ID needs the secret again.
- **Test sign-in** signs in now and says as whom: the app and directory (from a token for Azure Resource Manager, which any service principal can get), or the AWS ARN (from STS `GetCallerIdentity`, after assuming the role when one is set).
- A new credential is for admins only. An admin can let other roles give connections the credential, or every role that can create connections. Managing credentials needs the `cloud_credentials` permissions (Admin only by default), which an API key can never hold.
- Only the public clouds: Azure Government, Azure China and AWS GovCloud sign-in hosts aren't supported.
- **On a connection:** DataRoute asks the cloud for a token for each connection it opens (a run, a test, a table list) and signs in with it (as the password for Postgres; as an access token, with no user, for Azure SQL; as a bearer token for Blob Storage), so nothing on the connection expires. The connection must be encrypted (Postgres SSL mode `require` or stricter; Azure SQL Encrypt `yes` with the certificate checked; Blob Storage is always HTTPS), and an Azure token goes only to Azure's own hosts (`.postgres.database.azure.com`, `.database.windows.net`, `<account>.blob.core.windows.net`). A connection signs in with a password (or SAS token) or a credential, never both; switching to a credential deletes its stored password or SAS token.
- Giving a connection a credential, or changing the host, port, user or any other setting of a connection that has one, needs the right to use that credential. Renaming the connection doesn't. A credential a connection uses can't be deleted.
- A cloud refusing the sign-in fails the run (Failed, retried), as an unreachable database does, rather than a configuration error: a secret renewed in the cloud fixes it.

### Users, roles and the audit log

Two roles are built in: **Admin** may do everything; **Member** may view, create, edit and operate pipelines, view and use connections, and view runs. Admins can define **custom roles** from individual permissions (each shown in plain words in the role editor) and give them to users. Nobody can grant a permission they don't hold, or reset the password of, change the role of or delete a user whose role allows more than theirs.

Resetting a user's password signs them out everywhere. Deleting a user, or resetting a password, leaves the API keys they created working; both dialogs name those keys and link to them.

The **audit log** records who did what to which object: sign-ins, and every change to connections, pipelines, runs, users, roles, alert channels, API keys and the organisation's name. Updates record which fields changed, never their values. Reads and failed sign-ins are not recorded.

Sign-in is by email and password. After 5 failed attempts for one email from one address, further attempts are refused for 15 minutes.

### API keys

Scripts and CI call the API with an API key. Under **API keys**, choose a name, the permissions the key gets and when it expires (1 to 365 days, 90 by default). The key is shown once; DataRoute stores only its SHA-256.

- **It belongs to the organisation**, not to the person who made it, so automation keeps working after they leave. The list shows who created each key and can be filtered by creator.
- **Its permissions are its own**, fixed when it is created: never more than its creator holds, and never any to manage users, roles or other keys, so a leaked key can't leave access behind once revoked.
- **Rotate** gives a key a new secret and a new expiry under the same name and permissions. The old secret stops working at once, so update everything that uses it.
- **Revoke** deletes the key; it stops working at once.
- **Expiry:** the page marks a key two weeks before it expires, and the alert channels are told once. A key made to last two weeks or less is meant to be short and never warns.
- **Restricted connections:** a key can use a restricted connection only if it was made listing it, and only connections its maker can use may be listed. Unrestricted connections need no listing. Rotating a key keeps the list, less any connection deleted since.
- **Allowed addresses:** a key can be limited to addresses and ranges (`203.0.113.0/24`, one per line); from anywhere else it gets `403`. Empty, it works from any address. Unlike its permissions, the list can be changed later, under **Addresses**, by whoever could make the key. The address is the client's as forwarded by the proxies in `DATAROUTE_TRUSTED_PROXIES`.
- **Rate limit:** each key may make `DATAROUTE_API_KEY_RATE_LIMIT` requests a minute (600 by default); past that it gets `429` with `Retry-After`.
- **Audit:** what a key does is in the audit log as "API key <name>".

Send the key in an `Authorization` header. Through the web app the API is under `/api`:

```bash
curl -H "Authorization: Bearer drk_…" https://dataroute.example.com/api/pipelines
curl -X POST -H "Authorization: Bearer drk_…" https://dataroute.example.com/api/pipelines/<pipeline id>/runs
```

Only `Authorization: Bearer drk_…` is read as a key. Such a request is judged by the key alone (a session cookie is ignored) and needs no `X-Requested-With` header, which every other state-changing request must carry. Any other `Authorization` header, such as one a login proxy adds, is ignored and the session decides. Keys start with `drk_`, so a secret scanner can be given that pattern.

The API describes itself at `/openapi.json`, with interactive documentation at `/docs` (through the web app, `/api/openapi.json` and `/api/docs`). Its **Try it out** sends requests with your browser session, so it can read but not change anything: a state-changing request needs the `X-Requested-With` header, which the documentation page doesn't send, and there is no field to enter an API key.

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
| SQL Server | `localhost:11433` |

Sign in with `admin@dataroute.dev` / `password123`, or `member@dataroute.dev` / `member123` to see what a member sees.

**A Postgres to read and write.** A second database, `demo-db`, is seeded with a `src.demo_customers` table so you can build a pipeline right away. Create a connection with host `demo-db`, port `5432`, database `demo`, user `postgres`, password `demo`, and use schema `src` for a source or `dst` for a destination.

**A SQL Server to read.** `mssql` runs the AdventureWorks2022 sample database, which has several schemas. Its first start downloads the backup from GitHub into a volume and restores it, so it needs network access and takes a while; the image is `linux/amd64` (emulated on Apple Silicon). Create a SQL Server / Azure SQL connection with server `mssql`, port `1433`, database `AdventureWorks2022`, user `dataroute_reader`, password `Reader_dev1!`, and trust the server certificate. That login is read-only.

The compose file is for development only: its secret key and passwords are public. It sets `DATAROUTE_ALLOW_CONTROL_PLANE_DESTINATION=true`, so a **destination** may write into DataRoute's own database `db` (never into the schema holding DataRoute's tables); delete that line to restore the default, where it is refused. Reading from `db` is always refused.

### Apps on your machine, database in Docker

Use this for day-to-day development. You need:

- Python 3.12 (pinned in `engine/.python-version`) and [uv](https://docs.astral.sh/uv/). Use `uv`, not `pip`.
- Node 22.
- Docker, for the control-plane database and for most connector tests.

Start the database and set the environment. The key is a Fernet key for the encrypted secrets; generate your own:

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

Run the three engine processes, each in its own terminal with the same environment. Each serves `/metrics` (and the scheduler and worker their health probes) on `DATAROUTE_OPS_PORT`, so on one machine each needs its own, or the second fails with "Address already in use":

```bash
DATAROUTE_OPS_PORT=9112 uv run dataroute-api      # :8000, metrics on :9112
uv run dataroute-scheduler                        # probes and metrics on :9110
DATAROUTE_OPS_PORT=9111 uv run dataroute-worker   # probes and metrics on :9111
```

Run the UI:

```bash
cd web
npm ci
npm run dev                  # http://localhost:5173
```

The dev server proxies `/api` to `http://localhost:8000` and strips the prefix, so the browser sees one origin and session cookies work without CORS. Set `VITE_API_TARGET` to point it elsewhere.

To build a pipeline you also need databases to read from and write to. `demo-db` is not published to your machine, so point connections at your own Postgres instances, or use the full Docker stack above.

The SQL Server connector needs `pyodbc` and a system ODBC driver, which a plain `uv sync` does not install. Add `--extra azuresql` and the Microsoft driver to use it locally; the Docker images have both. AWS cloud credentials need botocore: add `--extra aws` (the API and worker images have it). Reading Parquet or Delta tables from Blob Storage needs pyarrow and deltalake: add `--extra azureblob` (the API and worker images have them, and the dev dependencies include them for the tests).

### Tests

```bash
cd engine && uv run pytest tests/ -q     # needs Docker for the connector and migration tests
cd web && npm test                       # vitest
cd web && npm run lint && npm run format:check && npm run build
cd web && E2E_BASE_URL=http://localhost:5180 npm run e2e   # Playwright, against a running stack
```

The end-to-end specs (`web/e2e/`) drive the SPA in Chromium against a running stack:
- signing in and the role gate;
- connections created through the form;
- a pipeline built in the wizard and run;
- pause, restart and delete;
- an API key used and revoked;
- phone width.

CI runs them on the production web image with `docker compose -f docker-compose.yml -f docker-compose.e2e.yml up -d --build db demo-db migrate api worker scheduler web`. They create what they use under unique names and never clean up, so point them at a throwaway stack. Run `npx playwright install chromium` once.

Without testcontainers installed, the connector tests skip. With Docker installed but not running they **fail** (a run that quietly skipped 30 tests and passed is worse than one that says so); set `DATAROUTE_ALLOW_SKIP_DOCKER=1` to skip them on purpose. CI sets `DATAROUTE_REQUIRE_DOCKER` and `DATAROUTE_REQUIRE_MSSQL`, so a skip there is a failure. The SQL Server integration tests also need the ODBC driver; CI runs them inside the worker image (the command is in `engine/CLAUDE.md`).

Changes land through pull requests. Once per clone, enable the hook that blocks direct pushes to `master`:

```bash
git config core.hooksPath .githooks
```

## Deployment

**This repository does not ship a production deployment.** `docker-compose.yml` is a development stack with public credentials. What it gives you are four images (three engine images and the web image), published for each release, and the rules below.

### What to run

| Piece | Image / command | How many | Notes |
|---|---|---|---|
| Control-plane Postgres | Any Postgres 16 you operate | 1 | Holds all state and the job queue. Back it up. |
| Migrations | `engine/Dockerfile.api` image, `alembic upgrade head` | Once per release | Run to completion before starting the new API, scheduler and workers. |
| Secret rotation | `engine/Dockerfile.api` image, `dataroute-rotate-secrets` | When you rotate `DATAROUTE_SECRET_KEY` | Re-encrypts stored secrets under the first key. See [Operating notes](#operating-notes). |
| API | `engine/Dockerfile.api`, `dataroute-api` | 1 or more | Listens on `8000`, which also answers its health probes. Metrics on `9110`. |
| Scheduler | `engine/Dockerfile.scheduler`, `dataroute-scheduler` | 1 | More is safe: the database prevents duplicate runs and duplicate alerts. Probes and metrics on `9110`. |
| Worker | `engine/Dockerfile.worker`, `dataroute-worker` | 1 or more | Scale out for throughput; workers claim runs through the database. Includes the SQL Server ODBC driver. Probes and metrics on `9110`. |
| Web | `web/Dockerfile`, `--target web` (nginx) | 1 or more | Serves the SPA and forwards `/api/*` to the API. Listens on `8080`. |

The images run as an unprivileged user (uid 10001) and start their process directly, so it receives `SIGTERM` itself.

### Steps

1. Provision Postgres and set `DATAROUTE_DB_URL` for every process.
2. Generate `DATAROUTE_SECRET_KEY` and `DATAROUTE_API_SESSION_SECRET` and keep them in your secret manager.
3. Run `alembic upgrade head` from the API image.
4. Create the first users with `python scripts/seed.py` from the API image, passing the four `DATAROUTE_SEED_*` variables shown in [Running locally](#apps-on-your-machine-database-in-docker). It creates one tenant, an admin and a member, and is safe to run again. Do not set `DATAROUTE_DEMO_DB_URL` outside development.
5. Start the API, the scheduler and at least one worker.
6. Run the web image, and put TLS in front of it.

### Releases and versions

DataRoute has one version for everything: the engine, the API, the web app and the images. It follows [semantic versioning](https://semver.org), tagged `vX.Y.Z`. Before 1.0, a minor release (0.**2**.0) may need you to act when upgrading.

- **Images:** each release publishes `ghcr.io/nathan-sauer/dataroute-api`, `-worker`, `-scheduler` and `-web`. Each is tagged `X.Y.Z`, `X.Y` (which follows the latest patch) and `latest` (the newest release); pin `X.Y.Z` or `X.Y` in a deployment. Run the same version of all four; the API reports its version in `/api/openapi.json` (`info.version`).
- **Release notes** are the [GitHub Releases](https://github.com/nathan-sauer/DataRoute/releases) and `CHANGELOG.md`, written from the commits since the last release. Read **⚠ BREAKING CHANGES** before upgrading: it lists the migrations, new or changed `DATAROUTE_*` settings and pipeline behaviour changes that need you to act.
- **Upgrading:** run `alembic upgrade head` from the new API image first (see [What to run](#what-to-run)), then replace the API, scheduler, workers and web.
- **Cutting a release** (maintainers): every merge to `master` updates one open release pull request with the next version and its notes. Merge it when you want to release; that tags the release and publishes the images. Commits must follow [conventional commits](https://www.conventionalcommits.org): `feat` and `fix` decide the next version. Pull request titles must not: a merge commit carries its title, and a typed title would list the change twice.

### Configuration

Every engine setting is an environment variable with the `DATAROUTE_` prefix.

**Required**

| Variable | Default | Notes |
|---|---|---|
| `DATAROUTE_DB_URL` | `postgresql://localhost/dataroute` | The control-plane database. Every process. |
| `DATAROUTE_SECRET_KEY` | none | Fernet key that encrypts connection passwords and alert webhook URLs, or a comma-separated list of keys during a [rotation](#operating-notes): the first encrypts, any of them decrypts. Set the **same** value on the API, the workers and the scheduler (which sends alerts), and keep every key until nothing is stored under it. A process with a malformed key refuses to start. Generate one with `uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. |
| `DATAROUTE_API_SESSION_SECRET` | none | API only, which refuses to start without it. A private random value: anyone who knows it can forge a session. |

**API**

| Variable | Default | Notes |
|---|---|---|
| `DATAROUTE_API_SESSION_HTTPS_ONLY` | `true` | Marks the session cookie `Secure`. Serve the UI over HTTPS and leave it on; set `false` only for plain-http development. |
| `DATAROUTE_API_SESSION_MAX_AGE_SECONDS` | `43200` | Session lifetime (12 hours). |
| `DATAROUTE_TRUSTED_PROXIES` | `127.0.0.1` | Comma-separated addresses or ranges of the proxies in front of the API (the web image, a load balancer, an ingress), whose `X-Forwarded-For` it believes. List every hop: the client is the first address, from the right, that isn't one of them, and it is what the sign-in limit and API keys' allowed addresses judge. Left at the default behind a proxy, every client looks like the proxy. Never list a range clients can send from, or they can claim any address. |
| `DATAROUTE_API_KEY_RATE_LIMIT` | `600` | Requests one API key may make a minute, counted by each API process, so N replicas allow up to N times this. `0` turns the limit off; at most `10000`. |

**Runs**

| Variable | Default | Notes |
|---|---|---|
| `DATAROUTE_RUN_TIMEOUT_SECONDS` | `86400` | How long one run may take (24 hours) unless its pipeline sets a limit. A run past it is stopped, recorded FAILED and retried like any failure. The API reads it too, to name the default in the UI, so set it on the API and the workers alike. |
| `DATAROUTE_ALLOW_CONTROL_PLANE_DESTINATION` | `false` | Lets *destination* connections use DataRoute's own database server. Sources are always refused, and so is the schema holding DataRoute's tables. Set it on the API and the workers alike. |
| `DATAROUTE_WORKER_ID` | the hostname | Identifies a worker. Give each worker process its own. |
| `DATAROUTE_BATCH_SIZE` | `1000` | Records per staging batch. |
| `DATAROUTE_WORKER_POLL_INTERVAL_SECONDS` | `5` | How often an idle worker looks for work. |
| `DATAROUTE_WORKER_HEARTBEAT_SECONDS` | `30` | How often a running worker renews its claim. Must be positive and below the stale threshold, or the process refuses to start. |
| `DATAROUTE_STALE_CLAIM_THRESHOLD_SECONDS` | `600` | A run whose worker stops renewing its claim for this long is re-queued, which counts as an attempt. |
| `DATAROUTE_SCHEDULER_INTERVAL_SECONDS` | `10` | How often the scheduler ticks. |

**Scheduler: history and alerts**

| Variable | Default | Notes |
|---|---|---|
| `DATAROUTE_RUN_RETENTION_DAYS` | `90` | Days of run history, and of sent alerts, to keep; `0` keeps everything. See [History retention](#operating-notes). |
| `DATAROUTE_AUDIT_RETENTION_DAYS` | `0` | Days of audit log to keep; `0`, the default, keeps it all. |
| `DATAROUTE_PUBLIC_URL` | none | Where people open the web app (`https://dataroute.example.com`), so alerts can link to their pipeline. |

**Every process**

| Variable | Default | Notes |
|---|---|---|
| `DATAROUTE_LOG_FORMAT` | `text` | `json` writes one JSON object per line, for a log collector; the images set it. |
| `DATAROUTE_OPS_PORT` | `9110` | Where each process serves `/metrics`, and the scheduler and worker `/livez` and `/readyz`. Keep it internal. |

### Serving the web app

Build the production image from `web/` with `docker build --target web -t dataroute-web .` (the default target is the Vite dev server). It runs nginx as an unprivileged user on port `8080` and does two things:

- `/api/*` goes to the API **with the `/api` prefix stripped**, since the API's routes are unprefixed. Set `API_UPSTREAM` to the API's address (default `http://api:8000`); nginx resolves it when it starts, so the name must resolve then.
- Every other path serves `index.html`, so a refresh on a page such as `/pipelines/new` works. A missing file under `/assets/` is a 404.

The SPA and the API share one origin through this proxy (no CORS is configured), so the UI must be reached through it. Terminate TLS in front of the image: the session cookie is `Secure` by default. If you use your own proxy instead, give it the same two rules, and never proxy bare paths such as `/pipelines` to the API, which would shadow the SPA's own pages.

The image sends `X-Forwarded-For`, so set `DATAROUTE_TRUSTED_PROXIES` on the API to its address (and to every proxy in front of it); otherwise the API sees every client as the web container. The compose stack gives the web container a fixed address (`10.211.88.10`) for this.

A login proxy in front (HTTP Basic auth, or an SSO proxy that forwards its own `Authorization` header) is fine: the API reads only `Bearer drk_…` as an API key and ignores any other `Authorization` header. Redact `Authorization` in any proxy or APM that logs request headers, since it carries API keys; DataRoute never logs it.

`web/check-image.sh` builds the image and checks these behaviours against a stub API; CI runs it.

### Health probes

Every engine process answers two probes. Both return `200` or `503`, and neither needs a session.

| Process | Port | Liveness | Readiness |
|---|---|---|---|
| API | `8000` | `GET /livez`: the server is answering requests. | `GET /readyz`: a `SELECT 1` on the control-plane database succeeds. |
| Scheduler | `DATAROUTE_OPS_PORT` (`9110`) | `GET /livez`: the scheduler has ticked within `DATAROUTE_STALE_CLAIM_THRESHOLD_SECONDS`. | `GET /readyz`: the same database check. |
| Worker | `DATAROUTE_OPS_PORT` (`9110`) | `GET /livez`: the worker's loop, or the heartbeat of the run it is executing, has moved within `DATAROUTE_STALE_CLAIM_THRESHOLD_SECONDS`. | `GET /readyz`: the same database check. |

- **Liveness never touches the database.** An outage makes every process unready but keeps it live, so the orchestrator waits for the database instead of restarting every pod, which would fix nothing. A failed loop iteration or heartbeat still counts as progress.
- **Readiness gates rollouts,** not traffic, for the scheduler and the worker: nothing routes requests to them.
- **Liveness can't see a stuck run.** A run hung inside a source or destination call keeps its heartbeat beating; the run's time limit is what ends it.
- The API's probes are on its public port, so `/api/livez` and `/api/readyz` are reachable through the web image. They reveal only whether the API can reach its database. The ops port should not be exposed.

On Kubernetes, point `livenessProbe` and `readinessProbe` at these paths. The liveness window is already ten minutes (the stale-claim threshold), so a short probe period with a `failureThreshold` of 3 is enough. Give the readiness probe a `timeoutSeconds` of at least 5: the database check waits up to 3 seconds to connect before answering 503. The images also define a Docker `HEALTHCHECK` on `/livez`.

### Metrics

Every engine process serves Prometheus metrics at `GET /metrics` on `DATAROUTE_OPS_PORT` (9110), as text or OpenMetrics, whichever the scraper asks for. Scrape all of them. The API's metrics are deliberately not on port 8000, which the web image exposes.

No metric carries a pipeline or organisation label: series would grow with every customer, and which pipeline is failing is the product's question (the UI and alerts answer it), not the metrics backend's. The database is the record of every run and its row counts; the counters below are the same events added up for operators and lose increments when a process restarts. For per-pipeline charts in Grafana, query `pipeline_runs` through a Postgres data source.

| Metric | Type | From | What it says |
|---|---|---|---|
| `dataroute_runs_finished_total{outcome}` | counter | worker | Runs a worker stopped executing: `succeeded`, `failed`, `config_error`, `cancelled`, `timed_out` (stopped at its time limit), `handed_back` (a graceful stop returned it to the queue) or `claim_lost` (cancelled, or re-queued under it). |
| `dataroute_run_duration_seconds{outcome}` | histogram | worker | Time a worker spent on a run, claim to finish. |
| `dataroute_rows_total{kind}` | counter | worker | Rows moved by successful runs: `extracted`, `inserted`, `updated`, `deleted` (the last three only where the destination can tell). |
| `dataroute_worker_busy` | gauge | worker | 1 while executing a run. Averaged over workers, it is utilisation. |
| `dataroute_worker_loop_errors_total` | counter | worker | Claiming or bookkeeping that raised, apart from runs' own failures. |
| `dataroute_heartbeat_failures_total` | counter | worker | Claim heartbeats that could not reach the database. Enough in a row and the sweep re-queues a live run. |
| `dataroute_runs_active{status}` | gauge | scheduler | Runs in each active status (`QUEUED` … `MERGING`), across the deployment, as of the last tick. |
| `dataroute_oldest_queued_run_age_seconds` | gauge | scheduler | How long the oldest run a worker could claim has waited; a retry still in its backoff doesn't count. |
| `dataroute_runs_enqueued_total{kind}` | counter | scheduler | Runs queued, `scheduled` or `retry`. |
| `dataroute_stale_claims_reclaimed_total` | counter | scheduler | Runs taken back from a worker that stopped heartbeating. |
| `dataroute_scheduler_tick_duration_seconds` | histogram | scheduler | Time per tick. |
| `dataroute_scheduler_tick_errors_total` | counter | scheduler | Ticks that raised. |
| `dataroute_scheduler_last_tick_timestamp_seconds` | gauge | scheduler | When the last tick finished without raising. |
| `dataroute_history_purged_total{table}` | counter | scheduler | Rows deleted under the retention settings: `pipeline_runs`, `audit_events` or `alert_deliveries`. |
| `dataroute_alerts_sent_total{outcome}` | counter | scheduler | Alert deliveries attempted: `sent`, `retry` (tried again later) or `failed` (given up). |
| `dataroute_alerts_pending` | gauge | scheduler | Alert deliveries waiting to be sent or retried, across the deployment, as of the last tick. |
| `dataroute_oldest_pending_alert_age_seconds` | gauge | scheduler | How long the oldest pending alert delivery has waited. |
| `dataroute_http_requests_total{method,route,status}` | counter | API | Requests by route template (`/pipelines/{pipeline_id}`), never the raw path. `route="unmatched"` is a request no route took, including the CSRF check's refusals. |
| `dataroute_http_request_duration_seconds{method,route}` | histogram | API | Request time by route template. |
| `dataroute_api_key_auth_total{outcome}` | counter | API | Requests that presented an API key: `ok`, `unknown` (no such key, or revoked), `expired`, `address` (used from an address the key doesn't allow) or `throttled` (over the rate limit). A climbing `expired` is usually a CI job whose key needs rotating. |

Each process also exports the client library's standard metrics: `process_resident_memory_bytes`, `process_cpu_seconds_total`, `process_open_fds` against `process_max_fds`, `process_start_time_seconds`, `python_gc_*` and `python_info`. With one process per container, they are close to each pod's own memory and CPU. They describe the process, not its container: memory against the container's limit, CPU throttling, restarts and OOM kills are visible only to the platform (on Kubernetes, the kubelet's cAdvisor metrics and kube-state-metrics, which DataRoute neither ships nor needs). An OOM kill shows up there as a restart, with nothing in DataRoute's own log; the run it was executing is re-queued and counts as an attempt.

The queue and alert gauges are read from the database by every scheduler replica, so they agree: aggregate them with `max`, never `sum`. Every other metric is per process; sum across pods.

Starting points for Prometheus alerts, based on general practice rather than thresholds measured for this system:

- Workers falling behind: `max(dataroute_oldest_queued_run_age_seconds) > 600`.
- Runs failing: `sum(rate(dataroute_runs_finished_total{outcome=~"failed|config_error"}[15m])) > 0`. The UI says which pipeline.
- Scheduler stopped (DataRoute's own alerts stop with it): `time() - max(dataroute_scheduler_last_tick_timestamp_seconds) > 300`.
- Workers dying mid-run (OOM, eviction): `increase(dataroute_stale_claims_reclaimed_total[1h]) > 0`.
- Alerts not getting through: `max(dataroute_oldest_pending_alert_age_seconds) > 1800`.

### Logs

Every engine process writes its log to stderr. With `DATAROUTE_LOG_FORMAT=json`, which the images set, each line is one JSON object:

```json
{"timestamp": "2026-10-24T02:21:40.112+00:00", "level": "WARNING", "logger": "dataroute.worker.executor", "message": "...", "worker_id": "worker-7d9f", "run_id": "…", "pipeline_id": "…"}
```

A worker's lines carry `worker_id`, and while it executes a run, `run_id` and `pipeline_id`, including the lines its heartbeat thread writes. A worker logs each run's start and how it finished, with a failed run's traceback. A traceback is one `exception` field, not many lines, and so is a crash. The API's own lines and uvicorn's access log go through the same formatter. In `text` format the same ids follow the message in brackets.

## Operating notes

- **Shutdown.** Give workers a stop grace period of at least two minutes. On `SIGTERM` a worker hands an extracting run back to the queue without spending a retry; a merge already under way is allowed to finish.
- **Run time limit.** A run past its limit (the pipeline's own, else `DATAROUTE_RUN_TIMEOUT_SECONDS`) is recorded FAILED with "The run exceeded its time limit of …", retried like any failure, and its pipeline is free at once. The database call it was blocked in is cancelled (Postgres and SQL Server both), which rolls back an unfinished merge. The limit is checked on every heartbeat, so it can fire up to `DATAROUTE_WORKER_HEARTBEAT_SECONDS` late. If the cancel can't reach the server (a dead network path), the worker stops reporting progress and its liveness probe fails after the stale-claim threshold, so the orchestrator restarts it. A CDC read is not cancelled; it has its own 15-minute bound.
- **History retention.** The scheduler deletes runs older than `DATAROUTE_RUN_RETENTION_DAYS`, sent alerts as old, and, only if you set `DATAROUTE_AUDIT_RETENTION_DAYS`, audit events. Never deleted: an active run, each pipeline's latest run, and its latest run holding the incremental watermark or CDC position the next run resumes from. It works in batches of 1,000 a tick, then hourly once caught up. Measured on Postgres at 3 million runs over 1,000 pipelines: about 36 ms a batch (99th percentile 71 ms), so a backlog of 2.2 million old runs (retention first switched on over a year of history) drains in about six hours of ticks without holding up scheduling. Postgres doesn't shrink a table after a purge: autovacuum frees the space for new rows, and only `VACUUM FULL` (which locks the table) gives it back to the disk. Record totals, run charts and run history cover only what is kept, and say from when.
- **Recovering from a bad read.** When rows were missed (a cursor that skipped rows, a source fixed after the fact) or a destination table was damaged, use **Restart from…** on the pipeline: from the beginning re-reads the whole table (a `CDC` pipeline re-snapshots, and under `HARD_DELETE` deletes destination rows the source no longer has), from a past run re-reads only what lies past that run's watermark. A failed restart run keeps the restart, so its retry reads from the same place; the restart clears only when a run succeeds. It needs `pipelines:update` and is in the audit log.
- **Secret key.** Keep `DATAROUTE_SECRET_KEY`. A secret stored under a key the variable no longer lists can't be read: its connection's runs end `CONFIG_ERROR`, and its alert channel can't be sent to, until it is entered again.
- **Rotating the secret key.** Give every process (API, workers, scheduler) the same value at each step, and finish each deploy before starting the next:
  1. Set `DATAROUTE_SECRET_KEY=<old>,<new>` and deploy. Nothing changes yet, but every process can now read the new key, so none fails on a secret written under it during the next rollout.
  2. Set `<new>,<old>` and deploy. New and re-entered secrets are encrypted under the new key from now on.
  3. Run `dataroute-rotate-secrets` (from the API image, with the same environment). It re-encrypts every stored secret under the first key in batches, and leaves a secret someone re-enters meanwhile as they entered it. It reports how many it re-encrypted, how many were already current, how many changed during the run and any no key can read (by id and name, never the value). It exits 0 only when every secret is under the first key; run it again until it does.
  4. `dataroute-rotate-secrets --check` writes nothing and exits 0 when no secret is left under an older key. Then set `<new>` alone and deploy.

  A secret no key can read was stored under a key that was lost; only re-entering it helps.
- **Control-plane connections are bounded.** Every process connects with a 10-second connect timeout, a 30-second `tcp_user_timeout` and TCP keepalives, so a connection whose server has gone (a failover, a dropped network path) errors in about 30 seconds instead of blocking for minutes. A long query is not affected.
- **Network reach.** The API and workers must reach your source and destination databases (the API connects for **Test**, table lists and pre-flight checks). Link-local addresses are always refused. Each connection's host is resolved, checked, and then connected to at the address checked, so a name can't pass the check and answer the driver's own lookup with another address (DNS rebinding). A host that doesn't resolve is refused for now and retried like any failed run.
- **CDC and replication slots.** Each CDC pipeline holds a replication slot on its source database, which retains WAL until runs consume it, so a paused CDC pipeline grows the source's WAL. Deleting a pipeline drops its slot when it can; if the last CDC pipeline on a database is removed, check for a leftover `dr_slot_*` slot and drop it with `pg_drop_replication_slot`.

## Known limits

- **Incremental reads see only committed rows past the watermark.** A row committed after a run with a cursor value below that run's watermark (a long transaction, or `updated_at` set when the transaction started) is never read; under `APPEND`, neither is a later row with exactly the watermark's value. Use a cursor set at commit, `FULL_LOAD` or `CDC` when that matters; **Restart from…** a run before the gap reads such rows once they are found.
- **Blob Storage folders:** columns and types come from a folder's 20 newest files, so an older file with a column they don't have, or a value that doesn't fit its column's type, fails the run as a configuration error naming the file and row; rewrite or move that file. Listing a container for the folder picker stops at 50,000 blobs. A Parquet file is read a row group at a time, so the worker holds its largest row group in memory. Nothing deletes from a folder: a rewritten file that drops rows leaves them in the destination, and a deleted file's rows stay, except under `FULL_LOAD` with `HARD_DELETE`, `SOFT_DELETE` or `REPLACE`.
- **Delta tables:** a worker or API whose environment sets `AZURE_STORAGE_ACCOUNT_KEY` (or `_ACCESS_KEY`, `_MASTER_KEY`) refuses Delta reads signed with a SAS: delta-rs would sign with that key instead.
- **DNS rebinding:** a SQL Server / Azure SQL connection is checked but not pinned to the checked address, because Azure SQL's gateway refuses a login made to an IP address; its driver resolves the name again. A Delta table is read by delta-rs, which makes its own connections and resolves the name again too; that name is always `<account>.blob.core.windows.net`, in Microsoft's zone. Neither DataRoute's database nor the cloud metadata service speaks SQL Server's protocol. An alert sent through an egress proxy (`HTTPS_PROXY`) isn't pinned either: the proxy resolves the name.
- **Restart from…** never empties the destination (rows the source deleted stay, except after a `CDC` + `HARD_DELETE` re-snapshot), can't rewind a `CDC` pipeline to an earlier position (only re-snapshot it), and offers only the watermarks of the 20 latest successful runs kept by history retention that measured the current cursor column; there is no typed value.
- **Alerts** are delivered at least once (a scheduler that dies after a receiver accepted an alert, before recording it, sends it again). A pipeline that fails and also misses its SLA alerts for each. A failed run that still had a retry, followed by a pause, a disable or a cancelled retry, never alerts, since nothing fails again. Nothing alerts while the scheduler itself is down; watch its last tick in Prometheus.
- **API keys:** the rate limit is per API process and one number for every key; a key's allowed addresses are only as good as `DATAROUTE_TRUSTED_PROXIES` (a proxy not listed hides the client, and a client-reachable range listed lets clients claim any address); a tenant with no alert channel sees an expiring key only on the page; and rotation has no overlap, so the old secret stops working the moment the new one is issued.
- **Access:** an unrestricted connection is open to everyone holding `connections:use` (browsing tables and schemas, which `pipelines:create` needs), for users and keys alike. Restricting one gates using its credentials, not seeing it or operating its existing pipelines, and admins can always use it. A key's list of restricted connections is fixed when it is made, like its permissions.
- **One organisation per deployment.** The database keeps a tenant id on every row, but only the seed script creates a tenant and nothing creates a second; sign-in is by email alone, so emails are unique in the deployment. Hosting several organisations in one deployment would need tenant-scoped sign-in and is not supported.
- **Throttling is per process.** Each API replica keeps its own sign-in failure and key request counts, a restart clears them, and behind a proxy the client address is the proxy's unless the proxy is in `DATAROUTE_TRUSTED_PROXIES`.
- **Sign-in is email and password only.** OAuth/SSO is not implemented.

## Repository layout

| Path | Contents |
|---|---|
| `engine/` | The Python package (`src/dataroute/`), tests, Alembic migrations and the three engine Dockerfiles. |
| `web/` | The React SPA and its Dockerfile. |
| `docs/superpowers/specs/` | Design documents for individual features. |
| `CLAUDE.md`, `engine/CLAUDE.md`, `web/CLAUDE.md` | The rules for working on the code: what holds everywhere, then the engine and API, then the SPA and its design system. |
| `docs/decisions/` | Why the rules are what they are: measurements, incidents and review findings. Read the relevant file before changing a rule. |
