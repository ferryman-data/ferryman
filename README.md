<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/ferryman-lockup-on-dark.svg">
    <img alt="Ferryman" src="docs/brand/ferryman-lockup.svg" height="56">
  </picture>
</h1>

Ferryman copies tables between databases on a schedule. You describe a **pipeline** in a web UI: one table from a *source* connection to a *destination* connection, how to read it, how to write it, and when to run. Ferryman runs it, keeps the destination in step, and shows you every run, its counts and its errors.

What it does, from its three ways to read a table to its access control, is on the guide's [overview](docs/site/index.md).

![The Overview page: record totals, run outcomes and the most recent runs](docs/site/screenshots/overview.png)

## Try it

With Docker and Compose, from a clone of this repository:

```bash
docker compose up --build
```

Then open http://localhost:5180. [Running locally](docs/site/running-locally.md) has the sign-in and a demo database to build pipelines on. This is the development stack, with public credentials: [Deployment](docs/site/deployment.md) is how to run the published images.

## Documentation

The guide is published at **https://docs.ferrymandata.dev/** with each release, from the pages in [`docs/site/`](docs/site/):

- [How it works](docs/site/index.md#how-it-works)
- [Connectors](docs/site/connectors.md): what each source and destination reads and writes, and the CDC prerequisites
- [Using Ferryman](docs/site/using.md): connections, pipelines, runs, alerts, the organization, users and roles, API keys
- [Cloud sign-in](docs/site/cloud-sign-in.md): Azure and AWS credentials, set up and checked end to end
- [Connections and pipelines as files](docs/site/files.md): the `ferryman` command: export, plan and apply
- [Running locally](docs/site/running-locally.md)
- [Deployment](docs/site/deployment.md): what to run, releases and upgrading, serving the web app, probes, metrics and logs
- [Configuration](docs/site/configuration.md): every `FERRYMAN_*` setting
- [Operating notes](docs/site/operations.md) and [known limits](docs/site/limits.md)

To preview it: `cd docs/site && npm ci && npm run dev`.

## Contributing

### Tests

```bash
cd engine && uv run pytest tests/ -q     # needs Docker for the connector and migration tests
cd engine && uv run ruff check . && uv run ruff format --check . && uv run mypy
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

Without testcontainers installed, the connector tests skip. With Docker installed but not running they **fail** (a run that quietly skipped 30 tests and passed is worse than one that says so); set `FERRYMAN_ALLOW_SKIP_DOCKER=1` to skip them on purpose. CI sets `FERRYMAN_REQUIRE_DOCKER` and `FERRYMAN_REQUIRE_MSSQL`, so a skip there is a failure. The Snowflake tests run against a real account, read from `SNOWFLAKE_TEST_ACCOUNT` and `SNOWFLAKE_TEST_PRIVATE_KEY_B64` (the user's PEM private key in base64, or the PEM's body alone); without them they skip, in CI too. The `Snowflake` workflow (`.github/workflows/snowflake.yml`), started by hand, runs them with the repository's secrets and sets `FERRYMAN_REQUIRE_SNOWFLAKE`. The SQL Server integration tests also need the ODBC driver; CI runs them inside the worker image (the command is in `engine/CLAUDE.md`).

Changes land through pull requests. Once per clone, enable the hook that blocks direct pushes to `master`:

```bash
git config core.hooksPath .githooks
```

## Repository layout

| Path | Contents |
|---|---|
| `engine/` | The Python package (`src/ferryman/`), tests, Alembic migrations and the three engine Dockerfiles. |
| `web/` | The React SPA and its Dockerfile. |
| `docs/site/` | The documentation site's pages and its VitePress project, published to GitHub Pages with each release. |
| `docs/superpowers/specs/` | Design documents for individual features. |
| `CLAUDE.md`, `engine/CLAUDE.md`, `web/CLAUDE.md` | The rules for working on the code: what holds everywhere, then the engine and API, then the SPA and its design system. |
| `docs/decisions/` | Why the rules are what they are: measurements, incidents and review findings. Read the relevant file before changing a rule. |

## License

Ferryman is licensed under the [Apache License 2.0 with the Commons Clause](LICENSE). Its source is public and it is free to use, but the Commons Clause makes it source-available, not open source as the Open Source Initiative defines it.

- **You may** use, copy, change and run Ferryman at no cost, for yourself or inside a business of any size, on production data included.
- **You may** charge for consulting on Ferryman, such as installing, configuring or integrating it for someone: the license file adds that permission to the standard clause.
- **You may not** sell it: charge for a product or service whose value comes entirely or substantially from Ferryman itself, whether the charge is for the software or for hosting it for others.

This is a summary. The license file is what holds.
