# Configuration


Every engine setting is an environment variable with the `FERRYMAN_` prefix.

Before the rename to Ferryman the prefix was `DATAROUTE_`. Those names are never read: every process, and the migrations, refuse to start while a `DATAROUTE_*` variable is set, and name it.

**Required**

| Variable | Default | Notes |
|---|---|---|
| `FERRYMAN_DB_URL` | `postgresql://localhost/ferryman` | The control-plane database. Every process. |
| `FERRYMAN_SECRET_KEY` | none | Fernet key that encrypts connection passwords and alert webhook URLs, or a comma-separated list of keys during a [rotation](./operations.md): the first encrypts, any of them decrypts. Set the **same** value on the API, the workers and the scheduler (which sends alerts), and keep every key until nothing is stored under it. A process with a malformed key refuses to start. Generate one with `uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. |
| `FERRYMAN_API_SESSION_SECRET` | none | API only, which refuses to start without it. A private random value: anyone who knows it can forge a session. |

**API**

| Variable | Default | Notes |
|---|---|---|
| `FERRYMAN_API_SESSION_HTTPS_ONLY` | `true` | Marks the session cookie `Secure`. Serve the UI over HTTPS and leave it on; set `false` only for plain-http development. |
| `FERRYMAN_API_SESSION_MAX_AGE_SECONDS` | `43200` | Session lifetime (12 hours). |
| `FERRYMAN_TRUSTED_PROXIES` | `127.0.0.1` | Comma-separated addresses or ranges of the proxies in front of the API (the web image, a load balancer, an ingress), whose `X-Forwarded-For` it believes. List every hop: the client is the first address, from the right, that isn't one of them, and it is what the sign-in limit and API keys' allowed addresses judge. Left at the default behind a proxy, every client looks like the proxy. Never list a range clients can send from, or they can claim any address. |
| `FERRYMAN_API_KEY_RATE_LIMIT` | `600` | Requests one API key may make a minute, counted by each API process, so N replicas allow up to N times this. `0` turns the limit off; at most `10000`. |

**Single sign-on (API)**

All unset by default: people sign in with an email and a password. [Single sign-on](./deployment.md#single-sign-on) has the steps.

| Variable | Default | Notes |
|---|---|---|
| `FERRYMAN_OIDC_ISSUER` | none | The OpenID Connect provider's issuer, starting with `https://` and written exactly as the provider's discovery document names it, a trailing slash included. Setting it turns single sign-on on; it needs the next two and `FERRYMAN_PUBLIC_URL`, or the API refuses to start. |
| `FERRYMAN_OIDC_CLIENT_ID` | none | The client registered with the provider for Ferryman. |
| `FERRYMAN_OIDC_CLIENT_SECRET` | none | That client's secret. Keep it in your secret manager. |
| `FERRYMAN_OIDC_NAME` | `single sign-on` | What the sign-in button calls the provider: "Sign in with Okta". Up to 40 characters. |
| `FERRYMAN_PASSWORD_SIGN_IN_EMAILS` | none | Comma-separated emails of the only accounts that may still sign in with a password: the ones kept for when the provider is down. Unset, everyone may. Refused without single sign-on set up, since it would leave everyone else no way in. |

**Runs**

| Variable | Default | Notes |
|---|---|---|
| `FERRYMAN_RUN_TIMEOUT_SECONDS` | `86400` | How long one run may take (24 hours) unless its pipeline sets a limit. A run past it is stopped, recorded FAILED and retried like any failure. The API reads it too, to name the default in the UI, so set it on the API and the workers alike. |
| `FERRYMAN_ALLOW_CONTROL_PLANE_DESTINATION` | `false` | Lets *destination* connections use Ferryman's own database server. Sources are always refused, and so is the schema holding Ferryman's tables. Set it on the API and the workers alike. |
| `FERRYMAN_WORKER_ID` | the hostname | Identifies a worker. Give each worker process its own. |
| `FERRYMAN_BATCH_SIZE` | `1000` | Records per staging batch. Must be positive. |
| `FERRYMAN_BLOB_READ_CONCURRENCY` | `8` | How many of a Blob Storage folder's files a run fetches at once, from `1` (one after another) to `64`. Each file up to 8 MiB is fetched whole, ahead of the read, over a kept-open connection of its own; rows still arrive in the folder's order. Raise it for a folder of many small files far from the worker; lower it if Storage answers 503 (busy). Workers only. |
| `FERRYMAN_WORKER_POLL_INTERVAL_SECONDS` | `5` | How often an idle worker looks for work. Must be positive. |
| `FERRYMAN_WORKER_HEARTBEAT_SECONDS` | `30` | How often a running worker renews its claim. Must be positive and at most half the stale threshold, or the process refuses to start. The workers read this, the scheduler reads the threshold and the API reads the threshold too (for a canceled run's hold on its place under a limit), and each checks only its own environment against the rule: set both, alike, on the workers, the scheduler and the API. An API given a short threshold and left with the default heartbeat refuses to start. |
| `FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS` | `600` | A run whose worker stops renewing its claim for this long is re-queued, which counts as an attempt. Must be at least twice the heartbeat; set on the workers too (see the heartbeat). Also how long a run canceled or stopped at its time limit keeps its place under a connection's limit on runs at once when its worker never lets go: the API stamps a cancel with it, so set it on the API as well, with the heartbeat beside it. |
| `FERRYMAN_SCHEDULER_INTERVAL_SECONDS` | `10` | How often the scheduler ticks. Must be positive; keep it well under the heartbeat, so the scheduler notices when the database was unreachable. |

**Scheduler: history and alerts**

| Variable | Default | Notes |
|---|---|---|
| `FERRYMAN_RUN_RETENTION_DAYS` | `90` | Days of run history, and of sent alerts, to keep; `0` keeps everything. See [History retention](./operations.md). |
| `FERRYMAN_AUDIT_RETENTION_DAYS` | `0` | Days of audit log to keep; `0`, the default, keeps it all. |
| `FERRYMAN_PUBLIC_URL` | none | Where people open the web app (`https://ferryman.example.com`), so alerts can link to their pipeline. The API reads it too when single sign-on is set up, to send the browser back there: set it on both. |

**Every process**

| Variable | Default | Notes |
|---|---|---|
| `FERRYMAN_LOG_FORMAT` | `text` | `json` writes one JSON object per line, for a log collector; the images set it. |
| `FERRYMAN_OPS_PORT` | `9110` | Where each process serves `/metrics`, and the scheduler and worker `/livez` and `/readyz`. Keep it internal. |
