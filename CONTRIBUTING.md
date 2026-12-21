# Contributing to Ferryman

Ferryman has one maintainer. Issues and pull requests are welcome, and each is read. This page says how to make one that can be merged.

Everyone taking part follows the [code of conduct](CODE_OF_CONDUCT.md). A vulnerability is reported privately, as the [security policy](SECURITY.md) says, never in an issue.

## Before you write code

- **A bug:** open an issue with the bug form, or go straight to a pull request when the fix is small.
- **A feature, a connector or a change in behavior:** open an issue first and wait for an answer. Ferryman is built for teams replicating databases and files on their own infrastructure ([`docs/decisions/product.md`](docs/decisions/product.md)), and a change is weighed against that reader. A pull request for something nobody agreed to may be declined however good its code is.
- **A question about using Ferryman:** read the [guide](https://docs.ferrymandata.dev/) first. If the guide is wrong or silent, that is a bug in the guide: open an issue.

## Your contribution's license

Ferryman is licensed under the [Apache License 2.0 with the Commons Clause](LICENSE). The licensor named there is the maintainer.

By submitting a contribution (a pull request, a patch, or code or text in an issue or a comment), you agree that:

- you license it to the licensor and to everyone who receives it from the project under the Apache License, Version 2.0, **without** the Commons Clause, including that license's patent grant;
- the licensor may distribute it as part of Ferryman under the project's license, as it is now or as it later becomes;
- you have the right to do this: the work is yours, or its owner (an employer, for example) allows you to submit it under these terms.

The pull request template has a box that says so. Tick it.

Why the plain Apache License: the Commons Clause forbids selling Ferryman, and the project's own license may need to change, to fix its wording or to drop the clause. A contribution that came in under today's exact terms could only move with its author's consent. Under these terms your work stays as free as you gave it, and the project stays able to change.

## Set up

[Running locally](docs/site/running-locally.md) is the whole setup: the full stack in Docker, or the apps on your machine with the database in Docker. You need Python 3.12 with [uv](https://docs.astral.sh/uv/) (never `pip`), Node 22 and Docker.

Once per clone, enable the hook that blocks direct pushes to `master`:

```bash
git config core.hooksPath .githooks
```

## The rules

The rules for the code are in three files, and their reasons in a fourth place:

| File | Covers |
|---|---|
| [`CLAUDE.md`](CLAUDE.md) | What holds everywhere: the invariants, what must change together, how to verify, commit and merge. |
| [`engine/CLAUDE.md`](engine/CLAUDE.md) | The engine, worker, scheduler and API. |
| [`web/CLAUDE.md`](web/CLAUDE.md) | The SPA and its design system's rules. |
| [`DESIGN_SYSTEM.md`](DESIGN_SYSTEM.md) | Soft Glass, the app's design language: read it before any change to the user interface. |
| [`docs/decisions/`](docs/decisions/) | Why each rule exists. Read the relevant file before changing or dropping a rule. |

They are named for the coding agent the maintainer works with, which loads them, and they are written for people too. A pull request is reviewed against them, by the maintainer and by Copilot ([`.github/copilot-instructions.md`](.github/copilot-instructions.md)). The ones most often missed:

- **Match the code beside yours.** Don't add a second way to do something the project already does one way.
- **Keep to the change.** No refactoring or cleanup beyond what the pull request is for. Report a larger problem in an issue.
- **Change one, change the other.** `CLAUDE.md` lists the pairs: the strategy matrix, the permissions, the naming rule, constants the API and the SPA share. A new route goes in `engine/tests/api/test_route_permissions.py`, a new setting in `docs/site/configuration.md`, a new connector in `docs/site/connectors.md`.
- **Keep the guide accurate.** [`docs/site/`](docs/site/) describes what Ferryman does now, for someone installing it for the first time. Change it in the same pull request as the behavior.
- **US English** on screen, in messages, the guide, code and stored names.

## Tests

Run these before you push. CI runs the same ones.

```bash
# Each line runs from the repository's root, in a subshell, so its cd doesn't carry to the next.
(cd engine && uv run pytest tests/ -q)     # needs Docker for the connector and migration tests
(cd engine && uv run ruff check . && uv run ruff format --check . && uv run mypy)
(cd web && npm test)                       # vitest
(cd web && npm run lint && npm run format:check && npm run build)
(cd web && E2E_BASE_URL=http://localhost:5180 npm run e2e)   # Playwright, against a running stack
(cd docs/site && npm ci && npm run build)  # for a change to the guide: a dead link fails it
deploy/helm/check-chart.sh                 # for a change to the chart: needs Docker, kind, kubectl and helm
```

The end-to-end specs (`web/e2e/`) drive the SPA in Chromium against a running stack:
- signing in and the role gate;
- connections created through the form;
- a pipeline built in the wizard and run;
- pause, restart and delete;
- an API key used and revoked;
- phone width.

CI runs them on the production web image with `docker compose -f docker-compose.yml -f docker-compose.e2e.yml up -d --build db demo-db migrate api worker scheduler web`. They create what they use under unique names and never clean up, so point them at a throwaway stack. Run `npx playwright install chromium` once.

Without testcontainers installed, the connector tests skip. With Docker installed but not running they **fail** (a run that quietly skipped 30 tests and passed is worse than one that says so); set `FERRYMAN_ALLOW_SKIP_DOCKER=1` to skip them on purpose. CI sets `FERRYMAN_REQUIRE_DOCKER` and `FERRYMAN_REQUIRE_MSSQL`, so a skip there is a failure. The SQL Server integration tests also need the ODBC driver; CI runs them inside the worker image (the command is in `engine/CLAUDE.md`).

The Snowflake tests run against a real account, read from `SNOWFLAKE_TEST_ACCOUNT` and `SNOWFLAKE_TEST_PRIVATE_KEY_B64` (the user's PEM private key in base64, or the PEM's body alone); without them they skip, in CI too. The `Snowflake` workflow (`.github/workflows/snowflake.yml`) runs them with the repository's secrets and can only be started by the maintainer. If your change touches `destinations/snowflake.py` or what every destination shares, and you have no account, say in the pull request that Snowflake was not run.

Say what you ran and what you could not. Never write that tests pass when you did not run them.

## Commits and pull requests

The changelog and the next version are written from the commits, so their form matters.

- **Commits** follow [conventional commits](https://www.conventionalcommits.org): `feat` (a minor release), `fix` and `perf` (a patch), `design` (listed in the changelog), and `docs`, `test`, `refactor`, `ci`, `chore` and `style` (hidden from it). The subject is a plain sentence about what changed for the user.
- **One commit per change.** A pull request may carry several changes, each its own commit with its own type. Don't squash unrelated changes together, and don't leave fixup commits.
- **`BREAKING CHANGE:` footer** on any commit an operator must act on when upgrading: a migration, a new or changed `FERRYMAN_*` setting, a pipeline that behaves differently. Say what to do.
- **The pull request's title is a plain sentence, never a conventional commit** (`feat: …`). The merge commit carries the title, and a typed one would list the change twice.
- **Never write the version anywhere.** The release pull request bumps it.
- **Rebase onto `master`** before you open the pull request and before it merges. The release tooling leaves out commits dated before the last release.

Then:

1. Fork the repository and branch from `master`. Name the branch for its largest change's type: `feat/…`, `fix/…`, `docs/…`, `chore/…`.
2. Push and open the pull request. Fill in the template.
3. CI runs once the maintainer approves it for a first-time contributor. A pull request from a fork gets no repository secrets, which nothing in CI needs.
4. Copilot reviews every pull request. Answer each of its findings: fix it, or reply on its thread with why not.
5. The maintainer merges, with a merge commit, when every CI job is green or skipped and every review thread is resolved.

Releases are the maintainer's: how they are cut is in the guide's [Deployment](docs/site/deployment.md#releases-and-versions) page.
