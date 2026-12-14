# Configuration


You configure the engine with environment variables. Every setting has the `FERRYMAN_` prefix.

**Required**

| Variable | Default | Notes |
|---|---|---|
| `FERRYMAN_DB_URL` | `postgresql://localhost/ferryman` | The control-plane database. Set it on every process. |
| `FERRYMAN_SECRET_KEY` | none | The Fernet key that encrypts connection passwords and alert webhook URLs. Set the **same** value on the API, the workers and the scheduler (the scheduler sends alerts). A process with a malformed key refuses to start. See the note under this table. |
| `FERRYMAN_API_SESSION_SECRET` | none | API only. The API refuses to start without it. Use a private random value, because anyone who knows it can forge a session. |

**The secret key.** Generate one with `uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. During a [rotation](./operations.md), `FERRYMAN_SECRET_KEY` can be a comma-separated list of keys, where the first key encrypts and any of them decrypts. Keep every key until nothing is stored under it.

**API**

| Variable | Default | Notes |
|---|---|---|
| `FERRYMAN_API_SESSION_HTTPS_ONLY` | `true` | Marks the session cookie `Secure`. Serve the UI over HTTPS and leave it on. Set `false` only for plain-http development. |
| `FERRYMAN_API_SESSION_MAX_AGE_SECONDS` | `43200` | How long a session lasts (12 hours). |
| `FERRYMAN_TRUSTED_PROXIES` | `127.0.0.1` | Comma-separated addresses or ranges of the proxies in front of the API (the web image, a load balancer, an ingress). The API believes the `X-Forwarded-For` these proxies send. List every hop. See the note under this table. |
| `FERRYMAN_API_KEY_RATE_LIMIT` | `600` | How many requests one API key may make per minute. Each API process keeps its own count, so N replicas allow up to N times this. `0` turns the limit off. The maximum is `10000`. |

**Trusted proxies.** The API reads the `X-Forwarded-For` list from the right and takes the first address that is not a listed proxy as the client. The sign-in limit and API keys' allowed addresses are checked against that address. If you leave the default behind a proxy, every client looks like the proxy. Never list a range clients can send from, or they can claim any address.

**Single sign-on (API)**

These are all unset by default, so people sign in with an email and a password. See [Single sign-on](./deployment.md#single-sign-on) for the steps.

| Variable | Default | Notes |
|---|---|---|
| `FERRYMAN_OIDC_ISSUER` | none | The OpenID Connect provider's issuer. It starts with `https://`. Write it exactly as the provider's discovery document names it. If the issuer there ends with a slash, include the slash. Setting it turns single sign-on on. It needs the next two settings and `FERRYMAN_PUBLIC_URL`, or the API refuses to start. |
| `FERRYMAN_OIDC_CLIENT_ID` | none | The client you registered with the provider for Ferryman. |
| `FERRYMAN_OIDC_CLIENT_SECRET` | none | That client's secret. Keep it in your secret manager. |
| `FERRYMAN_OIDC_NAME` | `single sign-on` | What the sign-in button calls the provider, as in "Sign in with Okta". It can be up to 40 characters long. |
| `FERRYMAN_PASSWORD_SIGN_IN_EMAILS` | none | Comma-separated emails of the only accounts that can still sign in with a password. These are the accounts you keep for when the provider is down. When it is unset, everyone can. A process that has this set without `FERRYMAN_OIDC_ISSUER` refuses to start, because the setting would leave everyone else with no way in. |

**Runs**

| Variable | Default | Notes |
|---|---|---|
| `FERRYMAN_ALLOW_PUBLISHED_SECRETS` | `false` | Development only. Lets a process start with the session secret or the encryption key that Ferryman's own repository publishes in its development compose file, which sets this. With it off, the API, the workers, the scheduler and `ferryman-rotate-secrets` refuse to start with either. Each process that starts with it on logs a warning. Never set it on a deployment. Set private values instead. |
| `FERRYMAN_RUN_TIMEOUT_SECONDS` | `86400` | How long one run may take (24 hours) unless its pipeline sets a limit. Ferryman stops a run that goes past it, records it as FAILED and retries it like any failure. The API also reads this setting, to name the default in the UI, so set it on both the API and the workers. |
| `FERRYMAN_ALLOW_CONTROL_PLANE_DESTINATION` | `false` | Lets *destination* connections use Ferryman's own database server. Sources still can't use that server, and no destination can use the schema that holds Ferryman's tables. Set it on both the API and the workers. |
| `FERRYMAN_WORKER_ID` | the hostname | Identifies a worker. Give each worker process its own value. |
| `FERRYMAN_BATCH_SIZE` | `20000` | How many rows a worker reads before it writes them to the destination's staging. Must be positive. Each batch costs at least one round trip to the destination, so a larger one is faster, most of all to a server far from the worker. A worker holds one batch in memory, so lower it for tables whose rows are very large. Some runs are not read in rows and ignore it (see the notes under this table). Workers only. |
| `FERRYMAN_BLOB_READ_CONCURRENCY` | `8` | How many of a Blob Storage folder's files a run fetches at once, from `1` (one after another) to `64`. A run fetches each file of up to 8 MiB whole, ahead of the read. Each fetch has its own kept-open connection. Rows still arrive in the folder's order. Raise it for a folder of many small files far from the worker. Lower it if Storage answers 503 (busy). Workers only. |
| `FERRYMAN_WORKER_POLL_INTERVAL_SECONDS` | `5` | How often an idle worker looks for work. Must be positive. |
| `FERRYMAN_WORKER_HEARTBEAT_SECONDS` | `30` | How often a running worker renews its claim. It must be positive and at most half the stale threshold, or the process refuses to start. Set it on the workers, the scheduler and the API (see the notes under this table). |
| `FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS` | `600` | When a run's worker stops renewing its claim for this long, the scheduler puts the run back in the queue, and that counts as an attempt. A run with no retries left is recorded as FAILED instead. It must be at least twice the heartbeat. Set it on the workers, the scheduler and the API (see the notes under this table). |
| `FERRYMAN_SCHEDULER_INTERVAL_SECONDS` | `10` | How often the scheduler ticks. It must be positive. Keep it well under the heartbeat, so the scheduler notices when the database was unreachable. |

**Runs that the batch size doesn't apply to.** A full load or an incremental run is not read in rows when it reads PostgreSQL, SQL Server, MySQL or MariaDB, or a folder of Parquet files, and writes to PostgreSQL, SQL Server or a Delta table. It moves about 8 MB of the table at a time, whatever `FERRYMAN_BATCH_SIZE` is set to. Such a run is still read in rows in three cases:

- It has a **Rows per run** limit.
- Its key is one the source doesn't declare.
- The table has a column of a type the destination doesn't read that way:
  - from PostgreSQL, `name[]` or a domain over a date, a time or a number, and into SQL Server also `json` and `jsonb`, an array, a `numeric` with no declared scale and `time with time zone`;
  - from MySQL, `bit`;
  - into a Delta table, a `numeric` with no declared scale or more decimal places than its column, `time with time zone` and an array.

Every other source and destination is read and written in rows.

**The heartbeat and the stale threshold.** The workers read the heartbeat. The scheduler reads the threshold, and so does the API (for a canceled run's hold on its place under a limit). Each process checks only its own environment against the rule that the heartbeat is at most half the threshold, so set both settings to the same values on the workers, the scheduler and the API. An API with a short threshold and the default heartbeat refuses to start.

The threshold is also how long a run that was canceled, or stopped at its time limit, still counts toward a connection's limit on concurrent runs if its worker never releases it. The API records the threshold on a run when it cancels the run.

**Scheduler: history and alerts**

| Variable | Default | Notes |
|---|---|---|
| `FERRYMAN_JOB_WAITING_ALERT_SECONDS` | `3600` | How long a job run may wait on something only a person can end (a paused pipeline, a paused or disabled connection) before the alert channels are told. `0` never tells them. Set on the scheduler. See [Jobs](./using.md#jobs). |
| `FERRYMAN_RUN_RETENTION_DAYS` | `90` | How many days of run history, and of sent alerts, to keep. `0` keeps everything. See [History retention](./operations.md). |
| `FERRYMAN_AUDIT_RETENTION_DAYS` | `0` | How many days of audit log to keep. The default, `0`, keeps it all. |
| `FERRYMAN_PUBLIC_URL` | none | The address where people open the web app (`https://ferryman.example.com`). Alerts use it to link to their pipeline. When single sign-on is set up, the API also reads it to send the browser back there, so set it on both the scheduler and the API. |

**Every process**

| Variable | Default | Notes |
|---|---|---|
| `FERRYMAN_LOG_FORMAT` | `text` | `json` writes one JSON object per line, for a log collector. The images set it. |
| `FERRYMAN_OPS_PORT` | `9110` | The port where each process serves `/metrics`. The scheduler and worker also serve `/livez` and `/readyz` there. Keep it internal. |
