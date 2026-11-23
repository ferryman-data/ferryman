# Deployment

Ferryman is four images (three engine images and the web image), published for each release, and the rules below. For one machine there is a ready compose file, [`docker-compose.release.yml`](#one-machine-with-docker-compose), which runs them with a Postgres of its own; anywhere else, you put the pieces together yourself. `docker-compose.yml` is a development stack with public credentials: never deploy it.

## What to run

| Piece | Image / command | How many | Notes |
|---|---|---|---|
| Control-plane Postgres | Any Postgres 16 you operate | 1 | Holds all state and the job queue. Back it up. |
| Migrations | `engine/Dockerfile.api` image, `alembic upgrade head` | Once per release | Run to completion before starting the new API, scheduler and workers. |
| Secret rotation | `engine/Dockerfile.api` image, `ferryman-rotate-secrets` | When you rotate `FERRYMAN_SECRET_KEY` | Re-encrypts stored secrets under the first key. See [Operating notes](./operations.md). |
| Files | `engine/Dockerfile.api` image, `ferryman export`, `plan` and `apply` | When you want them | Writes the connections and pipelines as YAML files, says what a set of files would change, and applies them, through the API with an API key. See [Connections and pipelines as files](./files.md). |
| API | `engine/Dockerfile.api`, `ferryman-api` | 1 or more | Listens on `8000`, which also answers its health probes. Metrics on `9110`. |
| Scheduler | `engine/Dockerfile.scheduler`, `ferryman-scheduler` | 1 | More is safe: the database prevents duplicate runs and duplicate alerts. Probes and metrics on `9110`. |
| Worker | `engine/Dockerfile.worker`, `ferryman-worker` | 1 or more | Scale out for throughput; workers claim runs through the database. Includes the SQL Server ODBC driver. Probes and metrics on `9110`. |
| Web | `web/Dockerfile`, `--target web` (nginx) | 1 or more | Serves the SPA and forwards `/api/*` to the API. Listens on `8080`. |

The images run as an unprivileged user (uid 10001) and start their process directly, so it receives `SIGTERM` itself.

## Steps

1. Provision Postgres and set `FERRYMAN_DB_URL` for every process.
2. Generate `FERRYMAN_SECRET_KEY` and `FERRYMAN_API_SESSION_SECRET` and keep them in your secret manager.
3. Run `alembic upgrade head` from the API image.
4. Create the first users with `python scripts/seed.py` from the API image, passing the four `FERRYMAN_SEED_*` variables shown in [Running locally](./running-locally.md#apps-on-your-machine-database-in-docker). It creates one organization, an admin and a member, and is safe to run again. Do not set `FERRYMAN_DEMO_DB_URL` outside development.
5. Start the API, the scheduler and at least one worker.
6. Run the web image, and put TLS in front of it.

## One machine, with Docker Compose

[`docker-compose.release.yml`](https://github.com/ferryman-data/ferryman/blob/master/docker-compose.release.yml) follows the steps above with the published images: a Postgres 16, the migration, the API, the scheduler, one worker and the web image. It builds nothing, so the file is all you need from the repository. It has no default secrets and stops with the variable's name when one is missing. It needs Docker Compose 2.17 or later.

Put an `.env` file beside it. [`.env.example`](https://github.com/ferryman-data/ferryman/blob/master/.env.example) is one to copy, with every variable and how to generate each secret:

```bash
FERRYMAN_VERSION=X.Y.Z
POSTGRES_PASSWORD=
FERRYMAN_SECRET_KEY=
FERRYMAN_API_SESSION_SECRET=
FERRYMAN_PUBLIC_URL=https://ferryman.example.com
```

| Variable | What to set |
|---|---|
| `FERRYMAN_VERSION` | The release to run, as `X.Y.Z`: the newest is on the [releases page](https://github.com/ferryman-data/ferryman/releases). All four images take it. |
| `POSTGRES_PASSWORD` | The password of the Postgres the file starts. It goes into `FERRYMAN_DB_URL`, so use letters and digits only (`openssl rand -hex 24`). Postgres reads it only when the volume is first created. |
| `FERRYMAN_SECRET_KEY` | A Fernet key: `docker run --rm --platform linux/amd64 ghcr.io/ferryman-data/ferryman-api:X.Y.Z python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Keep a copy somewhere else: without it, no stored connection password can be read. |
| `FERRYMAN_API_SESSION_SECRET` | A private random value (`openssl rand -hex 32`). |
| `FERRYMAN_PUBLIC_URL` | Optional. Where people open the web app, so alerts link to their pipeline. |
| `FERRYMAN_HTTP_PORT` | Optional. The port the web image is published on, on `127.0.0.1` only (`8080`). |

For the first start, add the first users' sign-ins to `.env` too. The stack creates one organization, an admin and a member from them, after the migration:

```bash
FERRYMAN_SEED_EMAIL=admin@example.com
FERRYMAN_SEED_PASSWORD=
FERRYMAN_SEED_MEMBER_EMAIL=member@example.com
FERRYMAN_SEED_MEMBER_PASSWORD=
```

Then:

```bash
docker compose -f docker-compose.release.yml up -d
```

`docker compose -f docker-compose.release.yml logs seed` says which accounts it created, or which variable is missing. Once you can sign in, take the four lines out of `.env`: they are passwords, and the seed never changes an account that exists, so it isn't how a password is reset. Without them the seed does nothing.

What it leaves to you:

- **TLS.** The web image is published on `127.0.0.1` only, and the session cookie is `Secure`: put a TLS proxy on the machine in front of that port. The proxy reaches the web container from the compose network's gateway, so add `FERRYMAN_TRUSTED_PROXIES=10.211.89.10,10.211.89.1` to `.env`; without it the API sees every client as the proxy, and they share one sign-in limit. Leave it unset when nothing is in front. To try the stack over plain http on the machine itself, set `FERRYMAN_API_SESSION_HTTPS_ONLY=false`, and never on a deployment people use.
- **Backups.** Everything Ferryman keeps is in the `pgdata` volume. Back it up, and `FERRYMAN_SECRET_KEY` with it.
- **Other settings.** The file passes only the variables above. Add any other [setting](./configuration.md) under `x-engine-env` in your copy, where every engine process reads it.
- **More workers:** `docker compose -f docker-compose.release.yml up -d --scale worker=3`.
- **Upgrading:** read the release's **⚠ BREAKING CHANGES**, change `FERRYMAN_VERSION`, and run `up -d` again. The migration runs first, and the rest start only when it has finished.
- **On an arm64 machine** (Apple Silicon), the images run under emulation: they are published for `linux/amd64` only, and the file asks for that platform. Slower, and fine for a trial; in Docker Desktop, turn on Rosetta.

## Releases and versions

Ferryman has one version for everything: the engine, the API, the web app and the images. It follows [semantic versioning](https://semver.org), tagged `vX.Y.Z`. Before 1.0, a minor release (0.**2**.0) may need you to act when upgrading.

- **Images:** built for `linux/amd64` only. Each release publishes `ghcr.io/ferryman-data/ferryman-api`, `-worker`, `-scheduler` and `-web`. Each is tagged `X.Y.Z`, `X.Y` (which follows the latest patch) and `latest` (the newest release), both moved only once all four images of a release are published, so they never name a mix of versions; pin `X.Y.Z` or `X.Y` in a deployment. Each release's page on GitHub lists its four images with their digests and the commands that pull them. Run the same version of all four; the API reports its version in `/api/openapi.json` (`info.version`).
- **Release notes** are the [GitHub Releases](https://github.com/ferryman-data/ferryman/releases) and the [changelog](./changelog.md), written from the commits since the last release. Read **⚠ BREAKING CHANGES** before upgrading: it lists the migrations, new or changed `FERRYMAN_*` settings and pipeline behavior changes that need you to act.
- **Upgrading:** run `alembic upgrade head` from the new API image first (see [What to run](#what-to-run)), then replace the API, scheduler, workers and web.
- **Cutting a release** (maintainers): every merge to `master` updates one open release pull request with the next version and its notes. Merge it when you want to release; that tags the release and publishes the images. Commits must follow [conventional commits](https://www.conventionalcommits.org): `feat` and `fix` decide the next version. Pull request titles must not: a merge commit carries its title, and a typed title would list the change twice.

## Serving the web app

Build the production image from `web/` with `docker build --target web -t ferryman-web .` (the default target is the Vite dev server). It runs nginx as an unprivileged user on port `8080` and does two things:

- `/api/*` goes to the API **with the `/api` prefix stripped**, since the API's routes are unprefixed. Set `API_UPSTREAM` to the API's address (default `http://api:8000`); nginx resolves it when it starts, so the name must resolve then.
- Every other path serves `index.html`, so a refresh on a page such as `/pipelines/new` works. A missing file under `/assets/` is a 404.

The SPA and the API share one origin through this proxy (no CORS is configured), so the UI must be reached through it. Terminate TLS in front of the image: the session cookie is `Secure` by default. If you use your own proxy instead, give it the same two rules, and never proxy bare paths such as `/pipelines` to the API, which would shadow the SPA's own pages.

The image sends `X-Forwarded-For`, so set `FERRYMAN_TRUSTED_PROXIES` on the API to its address (and to every proxy in front of it); otherwise the API sees every client as the web container. The compose stack gives the web container a fixed address (`10.211.88.10`) for this.

A login proxy in front (HTTP Basic auth, or an SSO proxy that forwards its own `Authorization` header) is fine: the API reads only `Bearer drk_…` as an API key and ignores any other `Authorization` header. Redact `Authorization` in any proxy or APM that logs request headers, since it carries API keys; Ferryman never logs it.

The image marks every page and file it serves with security headers:

- a content security policy that names only the app itself (its scripts, styles, fonts and requests all come from its own origin) and lets no page frame it;
- `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`.

The API sends the last three on everything it answers, through this proxy or on its own port. It sends no content security policy, since its `/docs` and `/redoc` pages load their scripts from a CDN. Two things follow for a deployment:

- **The web app can't be shown inside a frame** on another page, a portal or a dashboard included.
- **`Strict-Transport-Security` is your TLS proxy's to send.** The image speaks plain http behind it and can't know the site is reached over https. If you serve the built files from your own server instead of this image, send the same headers; they are in `web/security-headers.conf`.

`web/check-image.sh` builds the image and checks these behaviors against a stub API; CI runs it.

## Single sign-on

People can sign in through an OpenID Connect provider (Microsoft Entra ID, Okta, Google, Keycloak and others) as well as, or instead of, with a password. SAML is not supported.

1. **Register Ferryman with the provider** as a web application that uses the authorization code flow and has a client secret. Its redirect URI is your public URL followed by `/api/auth/sso/callback`, for example `https://ferryman.example.com/api/auth/sso/callback`. It asks for the `openid` and `email` scopes.
2. **Set these on the API** ([Configuration](./configuration.md)): `FERRYMAN_OIDC_ISSUER`, `FERRYMAN_OIDC_CLIENT_ID`, `FERRYMAN_OIDC_CLIENT_SECRET`, and `FERRYMAN_PUBLIC_URL` if it isn't set there already. `FERRYMAN_OIDC_NAME` names the provider on the sign-in button. With `docker-compose.release.yml`, put them in `.env`.
3. **Restart the API.** The sign-in page now offers **Sign in with** the provider beside the password form.

The issuer is the address the provider's discovery document is under, `<issuer>/.well-known/openid-configuration`, written exactly as that document's `issuer` names it: `https://login.microsoftonline.com/<tenant id>/v2.0` for Microsoft Entra ID, `https://<your domain>.okta.com` for Okta, `https://accounts.google.com` for Google. Use the issuer of your own tenant or organization, never one shared by every customer of the provider: anyone the issuer signs in with a matching email becomes that user.

**Who can sign in.** Someone signs in when a Ferryman user already has the email the provider gives for them, compared without case. Nothing creates a user or changes a role from the provider: add people under **Users** first, with the role they should have. Someone the provider signs in who has no user is told to ask an administrator. A provider that says an email is unverified (`email_verified: false`) is refused; one that doesn't say, as Microsoft Entra ID doesn't, is taken at its word.

**Turning passwords off.** Set `FERRYMAN_PASSWORD_SIGN_IN_EMAILS` to the emails of one or two administrators. Only they can then sign in with a password, which is what gets you in when the provider is down or its settings are wrong; everyone else uses the provider, and the sign-in page shows the password form only to someone who asks for it. Give those accounts long, unique passwords and keep them somewhere safe. Passwords are not deleted: unset the variable and they work again.

**Logs.** The provider sends the browser back to `/api/auth/sso/callback` with a sign-in code and a state in the address. Each works once, and neither signs anyone in without the browser's own session cookie and the client secret, but they are sign-in values. The API and the web image both leave them out of their access logs, which record that request by its path alone. A proxy of your own in front of the web image records the whole address unless you tell it otherwise: leave the query of that path out of its log if that log is widely read.

**What the API needs to reach.** It reads the provider's discovery document and signing keys and exchanges the sign-in code, all over HTTPS from the API to the provider. A sign-in that ends in no session returns to the sign-in page with a short explanation; the reason is in the API's log, as a warning starting "single sign-on ended in no session".

## Health probes

Every engine process answers two probes. Both return `200` or `503`, and neither needs a session.

| Process | Port | Liveness | Readiness |
|---|---|---|---|
| API | `8000` | `GET /livez`: the server is answering requests. | `GET /readyz`: a `SELECT 1` on the control-plane database succeeds. |
| Scheduler | `FERRYMAN_OPS_PORT` (`9110`) | `GET /livez`: the scheduler has ticked within `FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS`. | `GET /readyz`: the same database check. |
| Worker | `FERRYMAN_OPS_PORT` (`9110`) | `GET /livez`: the worker's loop, or the heartbeat of the run it is executing, has moved within `FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS`. | `GET /readyz`: the same database check. |

- **Liveness never touches the database.** An outage makes every process unready but keeps it live, so the orchestrator waits for the database instead of restarting every pod, which would fix nothing. A failed loop iteration or heartbeat still counts as progress.
- **Readiness gates rollouts,** not traffic, for the scheduler and the worker: nothing routes requests to them.
- **Liveness can't see a stuck run.** A run hung inside a source or destination call keeps its heartbeat beating; the run's time limit is what ends it.
- The API's probes are on its public port, so `/api/livez` and `/api/readyz` are reachable through the web image. They reveal only whether the API can reach its database. The ops port should not be exposed.

On Kubernetes, point `livenessProbe` and `readinessProbe` at these paths. The liveness window is already ten minutes (the stale-claim threshold), so a short probe period with a `failureThreshold` of 3 is enough. Give the readiness probe a `timeoutSeconds` of at least 5: the database check waits up to 3 seconds to connect before answering 503. The images also define a Docker `HEALTHCHECK` on `/livez`.

## Metrics

Every engine process serves Prometheus metrics at `GET /metrics` on `FERRYMAN_OPS_PORT` (9110), as text or OpenMetrics, whichever the scraper asks for. Scrape all of them. The API's metrics are deliberately not on port 8000, which the web image exposes.

No metric carries a pipeline or organization label: series would grow with every customer, and which pipeline is failing is the product's question (the UI and alerts answer it), not the metrics backend's. The database is the record of every run and its row counts; the counters below are the same events added up for operators and lose increments when a process restarts. For per-pipeline charts in Grafana, query `pipeline_runs` through a Postgres data source.

| Metric | Type | From | What it says |
|---|---|---|---|
| `ferryman_runs_finished_total{outcome}` | counter | worker | Runs a worker stopped executing: `succeeded`, `failed`, `config_error`, `canceled`, `timed_out` (stopped at its time limit), `handed_back` (a graceful stop returned it to the queue) or `claim_lost` (canceled, or re-queued under it). |
| `ferryman_run_duration_seconds{outcome}` | histogram | worker | Time a worker spent on a run, claim to finish. |
| `ferryman_rows_total{kind}` | counter | worker | Rows moved by successful runs: `extracted`, `inserted`, `updated`, `deleted` (the last three only where the destination can tell). |
| `ferryman_connector_import_failures` | gauge | API, worker | Connector modules the process could not import, counted when it first loads its connectors (a worker at startup, the API on first use). Above 0, its connectors are missing there: the catalog doesn't list them and runs of their pipelines fail, naming the module and its error. A fault in the image, not a setting. |
| `ferryman_worker_busy` | gauge | worker | 1 while executing a run. Averaged over workers, it is utilization. |
| `ferryman_worker_loop_errors_total` | counter | worker | Claiming or bookkeeping that raised, apart from runs' own failures. |
| `ferryman_heartbeat_failures_total` | counter | worker | Claim heartbeats that could not reach the database. Enough in a row and the sweep re-queues a live run. |
| `ferryman_runs_active{status}` | gauge | scheduler | Runs in each active status (`QUEUED` … `MERGING`), across the deployment, as of the last tick. |
| `ferryman_oldest_queued_run_age_seconds` | gauge | scheduler | How long the oldest run a worker could claim has waited; a retry still in its backoff doesn't count, nor a run waiting for room under its connection's limit. |
| `ferryman_runs_enqueued_total{kind}` | counter | scheduler | Runs queued: `scheduled`, `retry`, or `continue` (the next part of a capped read). |
| `ferryman_stale_claims_reclaimed_total` | counter | scheduler | Runs taken back from a worker that stopped heartbeating. |
| `ferryman_scheduler_tick_duration_seconds` | histogram | scheduler | Time per tick. |
| `ferryman_scheduler_tick_errors_total` | counter | scheduler | Ticks that raised. |
| `ferryman_scheduler_last_tick_timestamp_seconds` | gauge | scheduler | When the last tick finished without raising. |
| `ferryman_history_purged_total{table}` | counter | scheduler | Rows deleted under the retention settings: `pipeline_runs`, `audit_events` or `alert_deliveries`. |
| `ferryman_alerts_sent_total{outcome}` | counter | scheduler | Alert deliveries attempted: `sent`, `retry` (tried again later) or `failed` (given up). |
| `ferryman_alerts_pending` | gauge | scheduler | Alert deliveries waiting to be sent or retried, across the deployment, as of the last tick. |
| `ferryman_oldest_pending_alert_age_seconds` | gauge | scheduler | How long the oldest pending alert delivery has waited. |
| `ferryman_http_requests_total{method,route,status}` | counter | API | Requests by route template (`/pipelines/{pipeline_id}`), never the raw path. `route="unmatched"` is a request no route took, including the CSRF check's refusals. |
| `ferryman_http_request_duration_seconds{method,route}` | histogram | API | Request time by route template. |
| `ferryman_api_key_auth_total{outcome}` | counter | API | Requests that presented an API key: `ok`, `unknown` (no such key, or revoked), `expired`, `address` (used from an address the key doesn't allow) or `throttled` (over the rate limit). A climbing `expired` is usually a CI job whose key needs rotating. |

Each process also exports the client library's standard metrics: `process_resident_memory_bytes`, `process_cpu_seconds_total`, `process_open_fds` against `process_max_fds`, `process_start_time_seconds`, `python_gc_*` and `python_info`. With one process per container, they are close to each pod's own memory and CPU. They describe the process, not its container: memory against the container's limit, CPU throttling, restarts and OOM kills are visible only to the platform (on Kubernetes, the kubelet's cAdvisor metrics and kube-state-metrics, which Ferryman neither ships nor needs). An OOM kill shows up there as a restart, with nothing in Ferryman's own log; the run it was executing is re-queued and counts as an attempt.

The queue and alert gauges are read from the database by every scheduler replica, so they agree: aggregate them with `max`, never `sum`. Every other metric is per process; sum across pods.

Starting points for Prometheus alerts, based on general practice rather than thresholds measured for this system:

- Workers falling behind: `max(ferryman_oldest_queued_run_age_seconds) > 600`.
- Runs failing: `sum(rate(ferryman_runs_finished_total{outcome=~"failed|config_error"}[15m])) > 0`. The UI says which pipeline.
- Scheduler stopped (Ferryman's own alerts stop with it): `time() - max(ferryman_scheduler_last_tick_timestamp_seconds) > 300`.
- Workers dying mid-run (OOM, eviction): `increase(ferryman_stale_claims_reclaimed_total[1h]) > 0`.
- Alerts not getting through: `max(ferryman_oldest_pending_alert_age_seconds) > 1800`.

## Logs

Every engine process writes its log to stderr. With `FERRYMAN_LOG_FORMAT=json`, which the images set, each line is one JSON object:

```json
{"timestamp": "2026-10-24T02:21:40.112+00:00", "level": "WARNING", "logger": "ferryman.worker.executor", "message": "...", "worker_id": "worker-7d9f", "run_id": "…", "pipeline_id": "…"}
```

A worker's lines carry `worker_id`, and while it executes a run, `run_id` and `pipeline_id`, including the lines its heartbeat thread writes. A worker logs each run's start and how it finished, with a failed run's traceback. A traceback is one `exception` field, not many lines, and so is a crash. The API's own lines and uvicorn's access log go through the same formatter. In `text` format the same ids follow the message in brackets.
