# Deployment

Ferryman ships as four images, published for each release: three engine images and the web image. This page covers how to run them. There are three ways:

- **On one machine,** use the ready compose file, [`docker-compose.release.yml`](#one-machine-with-docker-compose). It runs the images with a Postgres of its own.
- **On Kubernetes,** use the [Helm chart](#kubernetes-with-helm). It runs the images on a Postgres that you provide.
- **Anywhere else,** put the pieces together yourself, from the table and steps below.

`docker-compose.yml` is a development stack with public credentials. Never deploy it.

## What to run

| Piece | Image / command | How many | Notes |
|---|---|---|---|
| Control-plane Postgres | Any Postgres 16 you operate | 1 | Holds all state and the job queue. [Back it up](./backup.md). |
| Migrations | `engine/Dockerfile.api` image, `alembic upgrade head` | Once per release | Let it finish before you start the new API, scheduler and workers. |
| Secret rotation | `engine/Dockerfile.api` image, `ferryman-rotate-secrets` | When you rotate `FERRYMAN_SECRET_KEY` | Re-encrypts stored secrets under the first key. See [Operating notes](./operations.md). |
| Files | `engine/Dockerfile.api` image, `ferryman export`, `plan` and `apply` | When you want them | Writes the connections and pipelines as YAML files, tells you what a set of files would change, and applies them. It works through the API with an API key. See [Connections and pipelines as files](./files.md). |
| API | `engine/Dockerfile.api`, `ferryman-api` | 1 or more | Listens on `8000`, which also answers its health probes. It serves metrics on `9110`. |
| Scheduler | `engine/Dockerfile.scheduler`, `ferryman-scheduler` | 1 | Running more is safe, because the database prevents duplicate runs and duplicate alerts. It serves probes and metrics on `9110`. |
| Worker | `engine/Dockerfile.worker`, `ferryman-worker` | 1 or more | Scale out for throughput. Workers claim runs through the database. Includes the SQL Server ODBC driver. It serves probes and metrics on `9110`. |
| Web | `web/Dockerfile`, `--target web` (nginx) | 1 or more | Serves the SPA and forwards `/api/*` to the API. Listens on `8080`. |

The images run as an unprivileged user (uid 10001). Each one starts its process directly, so the process receives `SIGTERM` itself.

## Steps

1. Provision Postgres and set `FERRYMAN_DB_URL` for every process.
2. Generate `FERRYMAN_SECRET_KEY` and `FERRYMAN_API_SESSION_SECRET` and keep them in your secret manager.
3. Run `alembic upgrade head` from the API image.
4. Create the first users with `python scripts/seed.py` from the API image. Pass it the `FERRYMAN_SEED_*` variables shown in [Running locally](./running-locally.md#apps-on-your-machine-database-in-docker). It creates one organization and its admin, and a member too when you name one, and you can safely run it again. Do not set `FERRYMAN_DEMO_DB_URL` outside development.
5. Start the API, the scheduler and at least one worker.
6. Run the web image, and put TLS in front of it.

## One machine, with Docker Compose

[`docker-compose.release.yml`](https://github.com/ferryman-data/ferryman/blob/master/docker-compose.release.yml) follows the steps above with the published images. It runs a Postgres 16, the migration, the API, the scheduler, one worker and the web image. It builds nothing, so the file is all you need from the repository. It has no default secrets. When one is missing, it stops and names the variable. It needs Docker Compose 2.17 or later.

Put an `.env` file beside it. You can copy [`.env.example`](https://github.com/ferryman-data/ferryman/blob/master/.env.example), which lists every variable and how to generate each secret:

```bash
FERRYMAN_VERSION=X.Y.Z
POSTGRES_PASSWORD=
FERRYMAN_SECRET_KEY=
FERRYMAN_API_SESSION_SECRET=
FERRYMAN_PUBLIC_URL=https://ferryman.example.com
```

| Variable | What to set |
|---|---|
| `FERRYMAN_VERSION` | The release to run, as `X.Y.Z`. The newest is on the [releases page](https://github.com/ferryman-data/ferryman/releases). All four images use it. |
| `POSTGRES_PASSWORD` | The password of the Postgres the file starts. It goes into `FERRYMAN_DB_URL`, so use letters and digits only (`openssl rand -hex 24`). Postgres reads it only when the volume is first created. |
| `FERRYMAN_SECRET_KEY` | A Fernet key: `docker run --rm ghcr.io/ferryman-data/ferryman-api:X.Y.Z python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Keep a copy somewhere else. Without it, the stored connection passwords can't be read. |
| `FERRYMAN_API_SESSION_SECRET` | A private random value (`openssl rand -hex 32`). |
| `FERRYMAN_PUBLIC_URL` | Optional. Where people open the web app, so alerts link to their pipeline. |
| `FERRYMAN_HTTP_PORT` | Optional. The port on `127.0.0.1` where the web image is published. The default is `8080`. |

For the first start, add the sign-ins of the first users to `.env` too. After the migration, the stack uses them to create one organization and its admin. A password needs at least 8 characters:

```bash
FERRYMAN_SEED_EMAIL=admin@example.com
FERRYMAN_SEED_PASSWORD=
```

To create a member as well (an account without an admin's rights), add both of its lines. One without the other stops the seed.

```bash
FERRYMAN_SEED_MEMBER_EMAIL=member@example.com
FERRYMAN_SEED_MEMBER_PASSWORD=
```

Then start the stack:

```bash
docker compose -f docker-compose.release.yml up -d
```

To see which accounts the seed created, or which variable is missing, run `docker compose -f docker-compose.release.yml logs seed`. Once you can sign in, take the `FERRYMAN_SEED_*` lines out of `.env`. They hold passwords, and the seed never changes an account that already exists, so you can't use it to reset a password. Without them, the seed does nothing.

You still need to take care of the following yourself:

- **TLS.** The file publishes the web image on `127.0.0.1` only, and the session cookie is `Secure`, so put a TLS proxy on the machine in front of that port.
  - The proxy reaches the web container from the compose network's gateway, so add `FERRYMAN_TRUSTED_PROXIES=10.211.89.10,10.211.89.1` to `.env`. Without that line, the API sees every client as the proxy, and all clients share one sign-in limit. Leave the variable unset if there is no proxy in front of the web image.
  - To try the stack over plain http on the machine itself, set `FERRYMAN_API_SESSION_HTTPS_ONLY=false`. Never set that on a deployment that people use.
- **Backups.** Everything Ferryman keeps is in the `pgdata` volume. Back up its database and keep a copy of `FERRYMAN_SECRET_KEY`. [Backup and restore](./backup.md) has the commands, and what to check after a restore.
- **Other settings.** The file passes only the variables above. Add any other [setting](./configuration.md) under `x-engine-env` in your copy, where every engine process reads it.
- **More workers.** Run `docker compose -f docker-compose.release.yml up -d --scale worker=3`.
- **Upgrading.** Read the release's **⚠ BREAKING CHANGES**, change `FERRYMAN_VERSION`, and run `up -d` again. The migration runs first, and the rest start only when it has finished.

## Kubernetes, with Helm

Each release publishes a Helm chart beside the images, as `oci://ghcr.io/ferryman-data/charts/ferryman`. The chart's version is the release's, and it runs the four images of that release. It follows the [steps](#steps) above: it runs the migration, then the API with the web image, the scheduler and the workers. It needs Helm 3.8 or later.

The chart doesn't include Postgres and never creates a secret. Before you install it, you need two things:

- **A Postgres 16** that the cluster can reach, with an empty database for Ferryman.
- **A Secret** in the namespace you install into, holding the values below. [The compose section](#one-machine-with-docker-compose) says how to generate the two keys.

```bash
kubectl create secret generic ferryman \
  --from-literal=FERRYMAN_DB_URL='postgresql://user:password@host:5432/ferryman' \
  --from-literal=FERRYMAN_SECRET_KEY='...' \
  --from-literal=FERRYMAN_API_SESSION_SECRET='...'
```

| Key | Read by | What it is |
|---|---|---|
| `FERRYMAN_DB_URL` | Every process | The control-plane database. |
| `FERRYMAN_SECRET_KEY` | Every process | The Fernet key that encrypts stored connection passwords. Keep a copy somewhere else. |
| `FERRYMAN_API_SESSION_SECRET` | The API | Signs sessions. |
| `FERRYMAN_OIDC_CLIENT_SECRET` | The API | Optional. The client secret for [single sign-on](#single-sign-on). |

For the first start, put the sign-in of the first admin in a second Secret. After the migration, the chart uses it once to create one organization and its admin. To create a member as well, add `FERRYMAN_SEED_MEMBER_EMAIL` and `FERRYMAN_SEED_MEMBER_PASSWORD`, both or neither.

```bash
kubectl create secret generic ferryman-seed \
  --from-literal=FERRYMAN_SEED_EMAIL='admin@example.com' \
  --from-literal=FERRYMAN_SEED_PASSWORD='...'
```

Then write a `values.yaml` and install the chart:

```yaml
existingSecret: ferryman
seed:
  existingSecret: ferryman-seed
config:
  FERRYMAN_PUBLIC_URL: https://ferryman.example.com
worker:
  replicas: 2
```

```bash
helm install ferryman oci://ghcr.io/ferryman-data/charts/ferryman --version X.Y.Z -f values.yaml
```

The install waits for the migration before it starts anything else. To see which accounts the seed created, run `kubectl logs job/ferryman-seed`. Once you can sign in, delete the `ferryman-seed` Secret and take `seed` out of your values. The seed runs only on the install and never changes an account that already exists.

| Value | Default | What to set |
|---|---|---|
| `existingSecret` | none | Required. The name of the Secret above. |
| `seed.existingSecret` | none | The name of the Secret with the first users. Leave it empty to create them yourself, as [step 4](#steps) describes. |
| `config` | `{}` | Every [setting](./configuration.md) that isn't a secret, as `FERRYMAN_*` names. The chart gives them to the API, the workers and the scheduler alike, so a setting that two processes must agree on is written once. Quote numbers and booleans. |
| `api.config` | `{}` | Settings for the API alone, in the same form. [Single sign-on](#single-sign-on) goes here: `FERRYMAN_OIDC_ISSUER`, `FERRYMAN_OIDC_CLIENT_ID`, `FERRYMAN_OIDC_NAME` and `FERRYMAN_PASSWORD_SIGN_IN_EMAILS`. Its client secret reaches the API alone, and a worker or scheduler given the issuer without it refuses to start. `FERRYMAN_PUBLIC_URL` stays in `config`, because the scheduler reads it too. |
| `extraEnv` | `[]` | More environment variables for every engine process, in the form of a container's `env`. Use it for a value that comes from another Secret. |
| `image.tag` | the chart's version | The release to run. Leave it empty, so the chart and the images stay one version. |
| `image.registry` | `ghcr.io/ferryman-data` | Where the four images are pulled from, for a cluster that pulls through a mirror. |
| `api.replicas`, `worker.replicas`, `scheduler.replicas` | `1` | How many of each to run. |
| `api.trustedProxies` | `[]` | The addresses or ranges of the proxies in front of the web port. See below. |
| `worker.terminationGracePeriodSeconds` | `120` | How long a stopping worker has to finish a merge before it is killed. |
| `api.resources`, `api.web.resources`, `worker.resources`, `scheduler.resources`, `migrate.resources` | none | Each container's requests and limits. |
| `service.type`, `service.port` | `ClusterIP`, `80` | The Service in front of the web container. |
| `ingress.enabled`, `ingress.host`, `ingress.className`, `ingress.annotations`, `ingress.tlsSecretName` | off | An Ingress for the Service. |
| `podAnnotations` | `{}` | Annotations for every pod, such as the ones your metrics scraper reads. |
| `identity.serviceAccountName`, `identity.podLabels` | none | The service account the API and worker pods run as, and labels for those pods, for a [secret store](./secret-stores.md#with-the-host-s-own-identity) that signs in with the host's identity. On AKS: a service account annotated `azure.workload.identity/client-id`, and the label `azure.workload.identity/use: "true"`. The chart creates no service account. |

You still need to take care of the following yourself:

- **TLS and the way in.** The chart makes one Service, for the web container on port 80. The session cookie is `Secure`, so whatever reaches that Service has to terminate TLS. That can be the chart's optional Ingress with your controller and certificate, or a gateway or load balancer of your own.
- **Trusted proxies.** The web container runs in the API's pod and reaches the API on `127.0.0.1`, which the API always trusts. Your ingress controller is one more proxy in front, so list its pods' addresses, or the range they come from, in `api.trustedProxies`. Without that list, the API sees every client as the ingress controller, and all clients share one sign-in limit. Never list the whole pod range of the cluster, because any pod could then claim to speak for any client.
- **Backups.** The chart keeps nothing in the cluster. Back up the database and keep a copy of `FERRYMAN_SECRET_KEY`, as [Backup and restore](./backup.md) describes.
- **Metrics.** Every engine container serves [metrics](#metrics) on the port named `ops` (9110, or `FERRYMAN_OPS_PORT` when `config` sets it). No Service exposes it. Scrape the pods directly.
- **Upgrading.** Read the release's **⚠ BREAKING CHANGES**, then run `helm upgrade ferryman oci://ghcr.io/ferryman-data/charts/ferryman --version X.Y.Z -f values.yaml` with the new version. The migration runs first, while the old processes keep running, and the new ones start only when it has finished. If the migration fails, the upgrade stops and `kubectl logs job/ferryman-migrate` says why.

The probes are the ones under [Health probes](#health-probes). A changed `config` value restarts the processes on the next `helm upgrade`. A changed Secret doesn't, so after you change one, restart the processes with `kubectl rollout restart deployment -l app.kubernetes.io/instance=ferryman`.

## Releases and versions

Ferryman has one version for everything: the engine, the API, the web app and the images. It follows [semantic versioning](https://semver.org), tagged `vX.Y.Z`. Before 1.0, a minor release (the middle number, as in 0.**2**.0) may need you to act when you upgrade.

- **Images.** Each release publishes `ghcr.io/ferryman-data/ferryman-api`, `-worker`, `-scheduler` and `-web`.
  - **Tags.** Each image is tagged `X.Y.Z`, `X.Y` (which follows the latest patch) and `latest` (the newest release). `X.Y` and `latest` move only once all four images of a release are published, so they always name one version. Pin `X.Y.Z` or `X.Y` in a deployment, and run the same version of all four images.
  - **Platforms.** Each image is built for `linux/amd64` and `linux/arm64` (AWS Graviton, Apple Silicon) under one name, and Docker pulls the one for its machine.
  - **Finding a version.** Each release's page on GitHub lists its four images with their digests and the commands that pull them. The API reports its version in `/api/openapi.json` (`info.version`).
- **Helm chart.** Each release publishes `oci://ghcr.io/ferryman-data/charts/ferryman` with the release's version, once its four images are published. See [Kubernetes, with Helm](#kubernetes-with-helm).
- **Release notes.** You can read them in the [GitHub Releases](https://github.com/ferryman-data/ferryman/releases) and the [changelog](./changelog.md). They are written from the commits since the last release. Read **⚠ BREAKING CHANGES** before upgrading. It lists the migrations, the new or changed `FERRYMAN_*` settings and the pipeline behavior changes that need you to act.
- **Upgrading.** Run `alembic upgrade head` from the new API image first (see [What to run](#what-to-run)). Then replace the API, scheduler, workers and web.
- **Cutting a release** (maintainers). Every merge to `master` updates one open release pull request with the next version and its notes. Merge that pull request when you want to release, which tags the release and publishes the images and the chart.
  - Commits must follow [conventional commits](https://www.conventionalcommits.org), because `feat` and `fix` decide the next version.
  - Pull request titles must not follow them. A merge commit carries the pull request's title, so a typed title would list the change twice.

## Serving the web app

Build the production image from `web/` with `docker build --target web -t ferryman-web .` (the default target is the Vite dev server). It runs nginx as an unprivileged user on port `8080` and does two things:

- It forwards `/api/*` to the API **with the `/api` prefix stripped**, because the API's routes are unprefixed. Set `API_UPSTREAM` to the API's address (default `http://api:8000`). nginx resolves it when it starts, so the name must resolve then.
- It serves `index.html` for every other path, so a refresh on a page such as `/pipelines/new` works. A missing file under `/assets/` is a 404.

The SPA and the API share one origin through this proxy, and no CORS is configured, so people must reach the UI through it. Terminate TLS in front of the image, because the session cookie is `Secure` by default. If you use your own proxy instead, give it the same two rules. Any proxy, in front of the image or in place of it, must let a request of 32 MB through, because a job's SQL can be over nginx's own default of 1 MB. It must also wait 5 minutes for an answer, because the API answers some requests only after your database has. The image is set to both. Never proxy bare paths such as `/pipelines` to the API, because that would shadow the SPA's own pages.

The image sends `X-Forwarded-For`, so set `FERRYMAN_TRUSTED_PROXIES` on the API to the web container's address (and to every proxy in front of it). Otherwise the API sees every client as the web container. The development compose stack (`docker-compose.yml`) gives the web container a fixed address (`10.211.88.10`) for this, and the release one `10.211.89.10`. The Helm chart runs the web container in the API's pod, where its address is `127.0.0.1`.

You can put a login proxy in front (HTTP Basic auth, or an SSO proxy that forwards its own `Authorization` header). The API reads only `Bearer drk_…` as an API key and ignores any other `Authorization` header. The header carries API keys, so redact `Authorization` in any proxy or APM that logs request headers. Ferryman never logs it.

The image marks every page and file it serves with security headers:

- a content security policy that names only the app itself (its scripts, styles, fonts and requests all come from its own origin) and stops any page from framing it;
- `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`.

The API sends the last three on everything it answers, through this proxy or on its own port. Its `/docs` and `/redoc` pages also carry a content security policy that names only the API itself. Swagger UI, ReDoc, the fonts and the icon those pages show are files in the API image, served under `/docs-assets/`, so the pages work with no outbound connection. The API's other answers are JSON and carry no policy.

These headers mean two things for a deployment:

- You can't show the web app inside a frame on another page. That includes a portal or a dashboard.
- Your TLS proxy is the one that has to send `Strict-Transport-Security`. The image speaks plain http behind the proxy and can't know the site is reached over https.

If you serve the built files from your own server instead of this image, send the same headers. They are in `web/security-headers.conf`.

`web/check-image.sh` builds the image and checks these behaviors against a stub API. CI runs it.

## Single sign-on

People can sign in through an OpenID Connect provider (Microsoft Entra ID, Okta, Google, Keycloak and others) as well as, or instead of, with a password. SAML is not supported.

1. **Register Ferryman with the provider** as a web application that uses the authorization code flow and has a client secret. Its redirect URI is your public URL followed by `/api/auth/sso/callback`, for example `https://ferryman.example.com/api/auth/sso/callback`. It asks for the `openid` and `email` scopes.
2. **Set these on the API** ([Configuration](./configuration.md)): `FERRYMAN_OIDC_ISSUER`, `FERRYMAN_OIDC_CLIENT_ID`, `FERRYMAN_OIDC_CLIENT_SECRET`, and `FERRYMAN_PUBLIC_URL` if it isn't set there already. `FERRYMAN_OIDC_NAME` names the provider on the sign-in button. With `docker-compose.release.yml`, put them in `.env`. With the Helm chart, put the client secret in the Secret and the rest in `api.config`, as [Kubernetes, with Helm](#kubernetes-with-helm) describes.
3. **Restart the API.** The sign-in page now offers **Sign in with** the provider beside the password form.

The issuer is the address that the provider's discovery document sits under, `<issuer>/.well-known/openid-configuration`. Write it exactly as that document's `issuer` names it:

- `https://login.microsoftonline.com/<tenant id>/v2.0` for Microsoft Entra ID,
- `https://<your domain>.okta.com` for Okta,
- `https://accounts.google.com` for Google.

Use the issuer of your own tenant or organization, never one shared by every customer of the provider. Anyone the issuer signs in with a matching email becomes that user.

**Who can sign in.** A person can sign in when a Ferryman user already has the email that the provider gives for that person. The comparison ignores case.

- Signing in through the provider never creates a user or changes a role, so add people under **Users** first, with the role they should have. If the provider signs in someone who has no user, Ferryman tells that person to ask an administrator.
- Ferryman refuses a sign-in when the provider says the email is unverified (`email_verified: false`). When the provider doesn't say either way, as Microsoft Entra ID doesn't, Ferryman accepts the email.

**Turning passwords off.** Set `FERRYMAN_PASSWORD_SIGN_IN_EMAILS` to the emails of one or two administrators. Only those administrators can then sign in with a password, which is how you get in when the provider is down or its settings are wrong. Everyone else uses the provider, and the sign-in page shows the password form only to someone who asks for it.

Give those administrator accounts long, unique passwords and keep them somewhere safe. Turning passwords off doesn't delete anyone's password. If you unset the variable, the passwords work again.

**Logs.** The provider sends the browser back to `/api/auth/sso/callback` with a sign-in code and a state in the address. Each works only once, and neither can sign anyone in without the browser's own session cookie and the client secret, but they are still sign-in values.

The API and the web image both leave the code and the state out of their access logs, and record that request by its path alone. A proxy of your own in front of the web image records the whole address unless you tell it otherwise. If that proxy's log is widely read, leave the query of that path out of it.

**What the API needs to reach.** The API reads the provider's discovery document and signing keys, and exchanges the sign-in code. It does all of this over HTTPS, from the API to the provider.

**When a sign-in fails.** The browser returns to the sign-in page with a short explanation. The reason is in the API's log, as a warning that starts "single sign-on ended in no session". When the provider refused, the warning has the provider's error code, such as `unauthorized_client` or `invalid_grant`. A wrong client secret shows up there, and so does a redirect URI that the provider doesn't have registered.

## Health probes

Every engine process answers two probes. Both return `200` or `503`, and neither needs a session.

| Process | Port | Liveness | Readiness |
|---|---|---|---|
| API | `8000` | `GET /livez`: the server is answering requests. | `GET /readyz`: a `SELECT 1` on the control-plane database succeeds. |
| Scheduler | `FERRYMAN_OPS_PORT` (`9110`) | `GET /livez`: the scheduler has ticked within `FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS`. | `GET /readyz`: the same database check. |
| Worker | `FERRYMAN_OPS_PORT` (`9110`) | `GET /livez`: the worker's loop, or the heartbeat of the run it is executing, has moved within `FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS`. | `GET /readyz`: the same database check. |

- Liveness doesn't touch the database. During a database outage, every process becomes unready but stays live, so the orchestrator waits for the database. Restarting every pod would fix nothing. A failed loop iteration or heartbeat still counts as progress.
- For the scheduler and the worker, readiness gates rollouts, not traffic, because nothing routes requests to them.
- Liveness can't see a stuck run. A run that hangs inside a source or destination call keeps its heartbeat beating. The run's time limit is what ends it.
- The API's probes are on its public port, so you can reach `/api/livez` and `/api/readyz` through the web image. They reveal only whether the API can reach its database. Don't expose the ops port.

On Kubernetes, point `livenessProbe` and `readinessProbe` at these paths. The [Helm chart](#kubernetes-with-helm) already does. The liveness window is already ten minutes (the stale-claim threshold), so a short probe period with a `failureThreshold` of 3 is enough. Give the readiness probe a `timeoutSeconds` of at least 5, because the database check waits up to 3 seconds to connect before it answers 503. The images also define a Docker `HEALTHCHECK` on `/livez`.

## Metrics

Every engine process serves Prometheus metrics at `GET /metrics` on `FERRYMAN_OPS_PORT` (9110), as text or OpenMetrics, whichever the scraper asks for. Scrape all of them. The API's metrics are deliberately kept off port 8000, which the web image exposes.

You don't need Prometheus to see whether the scheduler and the workers are alive. The [Processes page](./using#processes) shows each process, what it is doing and what is waiting, from the database. Use the metrics for what that page can't do: history, alerting when a process dies, and anything while the API or the database is down.

No metric carries a pipeline or organization label, because with such a label the number of series would grow with every customer. Which pipeline is failing is a question for the product, not for the metrics backend, and the UI and alerts answer it.

The database is the record of every run and its row counts. The counters below add up the same events for operators, and they lose increments when a process restarts. For per-pipeline charts in Grafana, query `pipeline_runs` through a Postgres data source.

| Metric | Type | From | What it says |
|---|---|---|---|
| `ferryman_runs_finished_total{outcome}` | counter | worker | Runs a worker stopped executing: `succeeded`, `failed`, `config_error`, `canceled`, `timed_out` (stopped at its time limit), `handed_back` (a graceful stop returned it to the queue) or `claim_lost` (the run was canceled, or the scheduler re-queued it, while the worker was still executing it). |
| `ferryman_sql_steps_finished_total{outcome}` | counter | worker | SQL steps of job runs a worker stopped executing: `succeeded`, `failed`, `config_error` (an error a retry would repeat), `timed_out`, `handed_back` (a graceful stop returned it to the queue) or `claim_lost` (canceled, or ended while the worker was still executing it). |
| `ferryman_run_duration_seconds{outcome}` | histogram | worker | Time a worker spent on a run, claim to finish. |
| `ferryman_rows_total{kind}` | counter | worker | Rows moved by successful runs: `extracted`, `inserted`, `updated`, `deleted` (the last three only where the destination can tell). |
| `ferryman_connector_import_failures` | gauge | API, worker | Connector modules the process could not import, counted when it first loads its connectors (a worker at startup, the API on first use). If it is above 0, those connectors are missing from that process. The catalog doesn't list them, and runs of their pipelines fail with a message that names the module and its error. This is a fault in the image, not a setting. |
| `ferryman_worker_busy` | gauge | worker | 1 while executing a run or a job's SQL step. Averaged over workers, it is utilization. |
| `ferryman_worker_loop_errors_total` | counter | worker | Claiming or bookkeeping that raised, apart from runs' own failures. |
| `ferryman_heartbeat_failures_total` | counter | worker | Claim heartbeats that could not reach the database. After enough of them in a row, the sweep re-queues a live run. |
| `ferryman_runs_active{status}` | gauge | scheduler | Runs in each active status (`QUEUED` … `MERGING`), across the deployment, as of the last tick. |
| `ferryman_oldest_queued_run_age_seconds` | gauge | scheduler | How long the oldest run a worker could claim has waited. A retry still in its backoff doesn't count, and neither does a run waiting for room under its connection's limit. |
| `ferryman_runs_enqueued_total{kind}` | counter | scheduler | Runs queued: `scheduled`, `retry`, or `continue` (the next part of a capped read). |
| `ferryman_stale_claims_reclaimed_total` | counter | scheduler | Runs taken back from a worker that stopped heartbeating. |
| `ferryman_scheduler_tick_duration_seconds` | histogram | scheduler | Time per tick. |
| `ferryman_scheduler_tick_errors_total` | counter | scheduler | Ticks that raised. |
| `ferryman_scheduler_last_tick_timestamp_seconds` | gauge | scheduler | When the last tick finished without raising. |
| `ferryman_history_purged_total{table}` | counter | scheduler | Rows deleted under the retention settings: `pipeline_runs`, `job_runs`, `audit_events` or `alert_deliveries`. |
| `ferryman_alerts_sent_total{outcome}` | counter | scheduler | Alert deliveries attempted: `sent`, `retry` (tried again later) or `failed` (given up). |
| `ferryman_alerts_pending` | gauge | scheduler | Alert deliveries waiting to be sent or retried, across the deployment, as of the last tick. |
| `ferryman_oldest_pending_alert_age_seconds` | gauge | scheduler | How long the oldest pending alert delivery has waited. |
| `ferryman_http_requests_total{method,route,status}` | counter | API | Requests by route template (`/pipelines/{pipeline_id}`), never the raw path. `route="unmatched"` is a request no route took, including the CSRF check's refusals. |
| `ferryman_http_request_duration_seconds{method,route}` | histogram | API | Request time by route template. |
| `ferryman_api_key_auth_total{outcome}` | counter | API | Requests that presented an API key: `ok`, `unknown` (no such key, or revoked), `expired`, `address` (used from an address the key doesn't allow) or `throttled` (over the rate limit). A climbing `expired` is usually a CI job whose key needs rotating. |

Each process also exports the client library's standard metrics: `process_resident_memory_bytes`, `process_cpu_seconds_total`, `process_open_fds` against `process_max_fds`, `process_start_time_seconds`, `python_gc_*` and `python_info`. With one process per container, they are close to each pod's own memory and CPU.

These metrics describe the process, not its container. Only the platform can see memory against the container's limit, CPU throttling, restarts and OOM kills. On Kubernetes, that means the kubelet's cAdvisor metrics and kube-state-metrics, which Ferryman neither ships nor needs. An OOM kill shows up there as a restart, with nothing in Ferryman's own log. The run the process was executing is re-queued and counts as an attempt.

Every scheduler replica reads the queue and alert gauges from the database, so they agree. Aggregate them with `max`, never `sum`. Every other metric is per process, so sum it across pods.

Here are starting points for Prometheus alerts. They are based on general practice, not on thresholds measured for this system:

- Workers falling behind: `max(ferryman_oldest_queued_run_age_seconds) > 600`.
- Runs failing: `sum(rate(ferryman_runs_finished_total{outcome=~"failed|config_error"}[15m])) > 0`. The UI says which pipeline.
- Scheduler stopped (Ferryman's own alerts stop with it): `time() - max(ferryman_scheduler_last_tick_timestamp_seconds) > 300`.
- Workers dying mid-run (OOM, eviction): `increase(ferryman_stale_claims_reclaimed_total[1h]) > 0`.
- Alerts not getting through: `max(ferryman_oldest_pending_alert_age_seconds) > 1800`.

## Logs

Every engine process writes its log to stderr. The images set `FERRYMAN_LOG_FORMAT=json`, which makes each line one JSON object:

```json
{"timestamp": "2026-10-24T02:21:40.112+00:00", "level": "WARNING", "logger": "ferryman.worker.executor", "message": "...", "worker_id": "worker-7d9f", "run_id": "…", "pipeline_id": "…"}
```

A worker's lines carry `worker_id`. While it executes a run, they also carry `run_id` and `pipeline_id`, and so do the lines its heartbeat thread writes. A worker logs each run's start and how it finished, with a failed run's traceback. A traceback, or a crash, is written as one `exception` field, not as many lines. The API's own lines and uvicorn's access log go through the same formatter. In `text` format, the same ids follow the message in brackets.
