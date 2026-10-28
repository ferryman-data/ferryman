# DataRoute

DataRoute copies tables between databases on a schedule. You describe a **pipeline** in a web UI: one table from a *source* connection to a *destination* connection, how to read it, how to write it, and when to run. DataRoute runs it, keeps the destination in step, and shows you every run, its counts and its errors.

- **Three ways to read a table:** a full copy, an incremental read past a cursor column, or change data capture (CDC) from the Postgres write-ahead log or a Delta table's change data feed.
- **Safe to retry.** Delivery is at-least-once, and every write is idempotent on the table's primary key, so a retry never produces duplicate rows.
- **No broker.** The job queue lives in the control-plane Postgres database. There is no Celery, Redis or message broker to run.
- **Watched.** Runs update live in the UI, failures and missed SLAs go to Slack or any webhook, and every process exports Prometheus metrics.
- **One organisation, with access control.** Permissions through built-in and custom roles, an audit log, and API keys for automation. Connection passwords and webhook URLs are stored encrypted (Fernet) and never returned by the API.

## Documentation

The guide is published at **https://nathan-sauer.github.io/DataRoute/** with each release, from the pages in [`docs/site/`](docs/site/):

- [How it works](docs/site/index.md#how-it-works)
- [Connectors](docs/site/connectors.md): what each source and destination reads and writes, and the CDC prerequisites
- [Using DataRoute](docs/site/using.md): connections, pipelines, runs, alerts, the organisation, users and roles, API keys
- [Cloud sign-in](docs/site/cloud-sign-in.md): Azure and AWS credentials, set up and checked end to end
- [Running locally](docs/site/running-locally.md)
- [Deployment](docs/site/deployment.md): what to run, releases and upgrading, serving the web app, probes, metrics and logs
- [Configuration](docs/site/configuration.md): every `DATAROUTE_*` setting
- [Operating notes](docs/site/operations.md) and [known limits](docs/site/limits.md)

To preview it: `cd docs/site && npm ci && npm run dev`.

## Contributing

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

## Repository layout

| Path | Contents |
|---|---|
| `engine/` | The Python package (`src/dataroute/`), tests, Alembic migrations and the three engine Dockerfiles. |
| `web/` | The React SPA and its Dockerfile. |
| `docs/site/` | The documentation site's pages and its VitePress project, published to GitHub Pages with each release. |
| `docs/superpowers/specs/` | Design documents for individual features. |
| `CLAUDE.md`, `engine/CLAUDE.md`, `web/CLAUDE.md` | The rules for working on the code: what holds everywhere, then the engine and API, then the SPA and its design system. |
| `docs/decisions/` | Why the rules are what they are: measurements, incidents and review findings. Read the relevant file before changing a rule. |
