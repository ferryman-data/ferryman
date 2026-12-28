# Constraints, testing, commands, CI and branching

Moved verbatim from CLAUDE.md on 2026-10-24. This is the record of why things are the way they are: measurements, incidents, review findings (`review M-14`, `UX review UX-08`) and the history behind each rule. Sessions don't load it and it is not kept current: the rules are in `CLAUDE.md`, `engine/CLAUDE.md` and `web/CLAUDE.md`, and the code has the final word. Record a new decision as a dated section at the end of the file it belongs to, rather than rewriting an old one.

### Key Constraints

- No Celery, Redis, or external message brokers — DB-backed queue only.
- No `pip`, `poetry`, `virtualenv` — `uv` only.
- No cron expressions — schedule types are `SLA_DRIVEN`, `FIXED_INTERVAL`, `MANUAL`.
- SQLite-compatibility required for tests — use dialect-agnostic types in models and migrations. SQLite returns naive datetimes from `DateTime(timezone=True)` columns; normalize when comparing with `datetime.now(timezone.utc)`.
- No `batch.clear()` after `iter(batch)` — creates an empty iterator. Use `batch = []` to start a new list.
- Control-plane/unit tests use `Base.metadata.create_all(engine)` with SQLite in-memory, not Alembic. The one exception is the dedicated migration test, which runs Alembic against real Postgres on purpose.

### Testing Requirements

- Every new module must have a corresponding test file.
- Tests use SQLite in-memory fixtures defined in `engine/tests/conftest.py` (`db_engine`, `session`, `tenant`, `source_config`, `dest_config`).
  **Foreign keys are enforced** on every SQLite test connection (a `connect` listener in `tests/conftest.py`; review L-19) — SQLite ignores them otherwise, and an FK bug passed every test.
  The models declare no `relationship()`, so `add_all` doesn't order inserts by FK: add/flush parents first.
- Connector tests use concrete subclass implementations, not mocks of the ABC, and run against real Postgres via the `pg_config` testcontainers fixture (`engine/tests/connectors/conftest.py`); they skip without Docker.
  Tests that need real Postgres live under `engine/tests/connectors/` even when they exercise API code (`test_pipeline_delete_lock.py`), because the fixture is there; it drops every schema before each test, so `Base.metadata.create_all` into `public` is safe.
  SQLite ignores `SELECT … FOR UPDATE`, so anything that depends on a row lock needs such a test.
- **Test timing traps** (two flakes traced to their causes, neither was load): `Settings.worker_id` read `socket.gethostname()` in a class-body default, so it was fixed at import and a host renamed afterwards disagreed with itself (it is a `default_factory` now); and a list test waited for a column header, which exists from the first render, before asserting on a row that only exists after the data loads.
  Wait for the thing you assert on, and when asserting something is *absent* wait first for the content that would contain it, or it passes before there is anything to find.
  A slow mocked response (`mockImplementation(() => new Promise(r => setTimeout(() => r(data), 300)))`) shows such a race at once.
- **Known intermittent test:** `tests/connectors/test_postgres_cdc.py::test_cdc_drain_deadline_checkpoints_only_what_was_received` failed once (2026-10-14) with `psycopg2.DatabaseError: error with status PGRES_COPY_BOTH and no message from the libpq`, from the replication read, and has passed every run since; the cause is unknown.
  If it fails again, re-run it alone and the job before suspecting a change, then investigate properly (loop it, check load and Docker timing, check whether an earlier test's walsender still holds the slot) rather than retrying or skipping it.
- Worker/scheduler tests mock only external boundaries (connectors, time) and use the real SQLite session; when the executor calls `validate_capabilities`, mock connectors must set `supported_strategies` / `supported_write_modes` / `supported_delete_strategies` (helpers `_make_fake_source` and `tests/worker/conftest.fake_destination`; four copies of the fake destination, one per worker test file, became that one in November 2026).
- A migration test (`tests/connectors/test_migrations.py`) runs `alembic upgrade head` against real Postgres and asserts **`compare_metadata(...) == []`** (types and server defaults included) — SQLite `create_all` does not exercise the migrations, and tests build their schema from the models, so the two must agree (review L-17/L-18).
  A model change without its migration now fails this test.
- All tests must pass before any commit (Docker running): `uv run pytest tests/ -q`. CI runs the same on every PR (see CI).

### Commands

```bash
# test
cd engine && uv run pytest tests/ -q
cd engine && uv run pytest tests/ -v --tb=short   # verbose

# azuresql integration tests need pyodbc + the ODBC driver, which aren't on the dev Mac
# (they pytest.skip there). Run them inside the driver-equipped worker image, with the
# Docker socket mounted so testcontainers can spawn SQL Server as a sibling. --user root:
# the image runs as an unprivileged user, and uv must create /opt/venv and use the socket. Verified
# passing against mcr.microsoft.com/mssql/server:2022-latest.
cd engine && docker build -f Dockerfile.worker -t dataroute-worker:dev .
docker run --rm --user root \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v "$PWD/engine":/app -w /app \
  -e UV_PROJECT_ENVIRONMENT=/opt/venv \
  -e TESTCONTAINERS_HOST_OVERRIDE=host.docker.internal \
  -e TESTCONTAINERS_RYUK_DISABLED=true \
  dataroute-worker:dev \
  uv run --extra azuresql pytest tests/connectors/test_azure_sql.py -v

# install dependencies
cd engine && uv sync

# add a dependency
cd engine && uv add <package>

# run entry points (requires DB)
cd engine && uv run dataroute-worker
cd engine && uv run dataroute-scheduler

# generate migration SQL (no DB needed)
cd engine && uv run alembic upgrade head --sql

# apply migrations (requires DB)
cd engine && DATAROUTE_DB_URL=postgresql://... uv run alembic upgrade head

# docker build
cd engine && docker build -f Dockerfile.worker -t dataroute-worker:dev .
cd engine && docker build -f Dockerfile.scheduler -t dataroute-scheduler:dev .
cd engine && docker build -f Dockerfile.api -t dataroute-api:dev .   # FastAPI + ODBC drivers; serves :8000

# run the API locally (needs a DB; set the env)
docker run -p 8000:8000 \
  -e DATAROUTE_DB_URL=postgresql://... \
  -e DATAROUTE_API_SESSION_SECRET=... -e DATAROUTE_SECRET_KEY=<fernet-key> \
  dataroute-api:dev
```

### CI

`.github/workflows/ci.yml` runs on every pull request and on pushes to `master`, as four jobs:
`engine` (`uv run pytest tests/` with Docker for testcontainers), `azure-sql` (builds the worker
image and runs `test_azure_sql.py` inside it, as in Commands), `images` (builds the scheduler and
API images) and `web` (lint, Prettier check, test, build, and `check-image.sh` for the production web image). Integration fixtures **skip** when Docker or the ODBC
driver is missing, which would let a broken CI setup pass green, so CI sets
`DATAROUTE_REQUIRE_DOCKER` / `DATAROUTE_REQUIRE_MSSQL` and `tests/conftest.py:unavailable` turns
those skips into failures. Use `unavailable(kind, reason)`, not `pytest.skip`, in any new
integration fixture, and pass `broken=True` when the dependency is installed but did not answer (a container that
would not start): that fails unless `DATAROUTE_ALLOW_SKIP_<kind>` is set, while something merely not installed (the
ODBC driver on a Mac) still skips. Actions are pinned (`setup-uv` publishes no floating major tag; uv is
pinned to the same version as the Dockerfiles). Nothing enforces a green run before merging:
the ruleset that would require it can't be applied on the current plan (see Branching).

### Branching

`master` is the default branch and changes land through pull requests. GitHub's own branch
protection is unavailable here — it requires Pro on a private repo — so the rule is enforced
by a tracked `pre-push` hook that refuses direct pushes to `master`/`main` and refuses to
delete them. **`core.hooksPath` is per-clone, so every clone must opt in:**

```bash
git config core.hooksPath .githooks
```

It is a guardrail, not protection: `--no-verify` bypasses it, a clone that skips the config
above is unprotected, and it cannot see anything done through the GitHub web UI.

The real ruleset is already written — `.github/rulesets/master.json`, with the reasoning in
that directory's README. It cannot be applied on the current plan (GitHub gates both classic
protection and rulesets behind Pro for private repos, returning 403), so apply it if the repo
ever goes public or onto a paid plan and treat the hook as belt-and-braces from then on.

**Merging.** One pull request per change, from a branch named for its commit type (`fix/…`, `chore/…`, `docs/…`, `feat/…`) and deleted after it merges.
Merge with a **merge commit**, not a squash: each fix is its own commit and its message explains the bug it fixes.
Merge only once all four CI jobs (`engine`, `azure-sql`, `images`, `web`) are green.

## A directory's CLAUDE.md loads only through the file tools (2026-10-24)

After the split, `web/CLAUDE.md` never appeared during a whole task in `web/`.

The test: a probe `CLAUDE.md`, created through the shell in a new folder under `web/`, was injected into context the moment the Read tool opened a file beside it.

Reading the same folder through `sed`, `grep` or `python3` injects nothing, and that task had been done entirely that way. (`web/CLAUDE.md` itself was also already in that session's context, because the session had written it.)

So the root file now says to open a file with the Read tool before changing anything in `engine/` or `web/`.

## Browser end-to-end specs (2026-10-25)

Until now every UI check beyond vitest was a Playwright script run by hand in one session, and none ran in CI. The dialog-button regression (#77) sat in production until one of those hand-run scripts compared styles before and after.

**What runs.** `web/e2e/` holds 12 Playwright specs, in Chromium:
- sign-in, the role gate, a refused password and a surviving deep link;
- source and destination connections created through the form, then Test;
- the wizard end to end, then Run now, then the run succeeding with extract equal to write;
- pause and resume, Restart from…, and delete;
- an API key used as a bearer token, refused on `/users`, then revoked to 401;
- phone width: the drawer, cards and no page overflow.

**What it runs against.** CI runs them in a fifth job, `e2e`, against `docker-compose.yml` plus `docker-compose.e2e.yml`. The override swaps the Vite dev server for the production nginx image, so the specs exercise what ships, including the `/api` prefix stripping that once broke `/api/docs`. The SQL Server services aren't started.

**Decisions:**
- **No retries.** A flake is a cause.
- **One worker.** Every spec shares the stack's one worker, so runs queue in order.
- **Role and name locators.**
- **An auto fixture** that fails a spec on a page error or an API 5xx, whatever the spec asserts.

**Checked:**
- 36 of 36 passing (`--repeat-each=3`) against the dev stack through Vite.
- 12 of 12 through nginx, using the image's own config template and the built `dist/`. The image itself couldn't be built in the sandbox, whose containers can't reach the npm registry.
- Removing `ConfirmDialog`'s portal fails the dialog spec, with two button heights in one dialog.
- `tsc -b` type-checks the specs (`tsconfig.e2e.json`), and vitest excludes them.

**Found while writing them, not fixed here:** the sign-in error is a plain `<p>` with no `role="alert"`, so a screen reader isn't told the sign-in failed. The spec asserts the visible text instead. `p.error` is the app-wide pattern for errors, so this needs its own change.

## Releases with release-please (2026-10-27)

- **Before this,** nothing was tagged or published. Versions disagreed and nothing read them: `engine/pyproject.toml` said 0.1.0, `web/package.json` 0.0.0, the API hard-coded 0.1.0, and each connector class said `version = "1.0.0"`.
- **The user's choices:**
  - one product version, SemVer, starting at v0.1.0. Pre-1.0 because the project still changes behaviour (the Delta cursor changed meaning the same day);
  - releases cut by release-please;
  - images published to GHCR;
  - the connector versions removed.
- **One source.** The version is `engine/pyproject.toml`'s. The API reads it from the installed package (`dataroute.VERSION`, `importlib.metadata`), which the images install before copying the source. The SPA's `package.json` and lockfile carry no version: it is a private package that ships with the engine. `tests/test_version.py` checks that pyproject, `uv.lock`, the installed package and release-please's manifest agree, and that the SPA has none. The connectors' `version` attributes were dead metadata, never read, and are gone.
- **release-please** (action v5, library 17.6.0, the version the action runs; see below):
  - `release-type: simple` at the root, so a change anywhere releases. A Python package at `engine/` would release only engine changes.
  - `extra-files` points it at pyproject's `$.project.version`; checked with its own TOML updater.
  - `bump-minor-pre-major`: a breaking change stays 0.x.
  - `bootstrap-sha` is master at the time (`4510ece`), so the first release lists what came after. A changelog of 336 earlier commits would be noise; that history is the log and these records.
  - The manifest starts at 0.0.0, and `initial-version` makes the first release 0.1.0 (below).
  - `design:` commits, the repository's own type, get a Design section; docs, tests, refactors, CI, chores and style are hidden.
  - `CHANGELOG.md` is release-please's to create: it inserts each release right under its first heading, so a hand-written intro ended up after the first release (measured with its updater). The intro is the README's "Releases and versions".
- **`uv.lock` isn't release-please's to bump.** Its TOML updater can't select the project's entry: the filter `$.package[?(@.name==...)]` matched nothing, in three spellings. So the workflow's `lock` job runs `uv lock` on the release PR's branch after each update, and `tests/test_version.py` fails the PR if the two disagree.
- **Images** are built in the same workflow as the release, because a release made with `GITHUB_TOKEN` starts no other workflow. Each is tagged `X.Y.Z`, `X.Y` and `latest` by `docker/metadata-action`, and from the release's tag, not master's head (`latest` corrected below).
- **Tokens.** A PR or push made with `GITHUB_TOKEN` runs no CI, and CI must be green on all five jobs before a merge. So the workflow uses `secrets.RELEASE_PLEASE_TOKEN` when set: a fine-grained token with contents and pull-requests write on this repository. Without it, release-please still works, but the release PR shows no checks, and the repository must allow GitHub Actions to create pull requests (Settings → Actions → General).
- **Not checked here:** the workflow has never run. Running actionlint in a container was refused in this sandbox, and release-please's dry run needs a GitHub token. The YAML parses; the config, and the outputs the jobs read (`release_created`, `version`, `tag_name`, `prs_created`, `pr.headBranchName`), were checked against the action's and the library's source.

## The first release run (2026-10-27)

The merge of the release setup (#113) ran the workflow for the first time. It couldn't open its pull request (the repository didn't yet allow GitHub Actions to create one), but the commit it pushed to its branch showed three mistakes in the setup above:

- **It proposed 1.0.0.** With no release tagged, release-please doesn't read the manifest's 0.0.0 as a release ("Expected 1 releases, only found 0"); it starts at the strategy's `initialReleaseVersion()`, which is 1.0.0 unless the package sets `initial-version` (`strategies/base.js`). The config now sets 0.1.0, and `tests/test_version.py` checks that the first release stays below 1.0.
- **It listed the change twice.** Merge commits carry the pull request's title in their body ("Merge pull request #113 from …", then "feat: versioned releases …"). release-please splits a commit's body at every paragraph that starts with a conventional-commit type (`splitMessages` in `commit.js`), so the merge counted as a second `feat` beside the branch's own commit. Squash merging would avoid it but drops the branch's commits, which the merge-commit rule keeps. So a pull request's title is a plain sentence; the type belongs to its commits and its branch name. #113's merge is already in the history, so the first release's notes list it twice unless the line is removed from the release pull request before it is merged.
- **Its branch is `release-please--branches--master--components--dataroute`,** not `release-please--branches--master`: release-please adds the component, from `package-name`, whatever `include-component-in-tag` says. The release tag is still `vX.Y.Z`.

## The first release, v0.1.0 (2026-10-27)

- **The token needed three permissions.** The release PR opened only with `RELEASE_PLEASE_TOKEN` set, a fine-grained token on this repository with Contents, Pull requests and Issues read and write (Issues for its `autorelease: pending` label). With one missing, the run failed on its first call: "Resource not accessible by personal access token" listing pull requests.
- **#113's duplicate was removed by hand** from the release PR's `CHANGELOG.md` and description before the merge, as planned above. v0.1.0's notes list each change once.
- **The library is 17.6.0, not 17.11.2.** The setup above was checked against release-please 17.11.2 from npm; the action's log says `Running release-please version: 17.6.0`. The code it relies on is the same in 17.6.0 (checked): `initialReleaseVersion()` and the `initial-version` option, `splitMessages`, the branch component and the `autorelease: pending` label. The config's `$schema` now names 17.6.0. The action is pinned to `v5`, a moving tag, so its library can change with it.
- **Images are also tagged `latest`.** `docker/metadata-action` adds `latest` beside a semver tag by default (`flavor: latest=auto`), which the setup above didn't say. The user kept it: it follows the newest release, and the README tells deployments to pin `X.Y.Z` or `X.Y`.
- **The images are private,** as the repository is: pulling needs `docker login ghcr.io` with a token that can read packages, until each package's visibility is changed.

## The guide on GitHub Pages (2026-10-28)

- **Asked for:** publish the project's documentation with GitHub Pages, now that the account has a paid plan.
- **Public.** On a personal paid plan a Pages site is public even though the repository is private; only Enterprise Cloud restricts who can read one. The user accepted that, so the site carries the user and operator guide only: the decision records and specs stay in the repository.
- **One copy.** The README's sections (connectors, using DataRoute, running locally, deployment, configuration, operating notes, known limits) moved word for word into pages under `docs/site/`, with `docs/cloud-sign-in.md`; links between sections became links between pages, written as `./page.md` so they work on GitHub and on the site. The README keeps what DataRoute is, links into the guide, how to run the tests, and the repository layout. Keeping the README whole beside the site would have meant two copies to keep in step. The rules that named the README's tables now name the pages.
- **VitePress** (1.6.4, pinned exactly), the user's choice over MkDocs Material and Jekyll: it is built on Vite, which `web/` already uses, with local search, a sidebar and dark mode. Its own package in `docs/site/`, apart from the SPA's.
- **Published with each release** (`docs.yml`, called by `release.yml`'s `docs` job with the release's tag), so the site describes the images people can pull. The workflow's own ref stays master, which the `github-pages` environment deploys from, and it checks out the tag. It can be run by hand with any ref; v0.2.0 predates `docs/site/`, so the first publish is the next release's, or a manual run on master.
- **CI builds it** (a sixth job, `docs`): VitePress fails a build on a dead link between pages, so a broken link fails the pull request, not the release. Links to the local stack (`localhost`) are meant and allowed (`ignoreDeadLinks: 'localhostLinks'`). VitePress doesn't check anchors; those the pages link to were checked in the built HTML.
- **Escaped:** VitePress compiles a page through Vue, which read the `<name>` in "API key <name>" as an element and failed; it is `&lt;name&gt;`, the same on GitHub.
- **Not checked here:** the Pages actions (`upload-pages-artifact@v3`, `deploy-pages@v4`) have not run; they first run on a release or a manual run, after the repository's Pages source is set to GitHub Actions.


## Screenshots in the guide (2026-10-28)

- **Asked for:** screenshots of every area a user sees, in the dark theme (the app's default), from the real stack by a script.
- **A script, not a suite.** `web/e2e/docs/screenshots.spec.ts` under its own config (`playwright.screenshots.config.ts`, `npm run screenshots`); the main config ignores `e2e/docs/`, and CI never runs it. It makes its data through the API on a fresh stack (it stops if any connection exists), runs real runs (six on one pipeline, for the charts; one that fails on a wrong password, for the error), and writes `docs/site/screenshots/`. Its names are fixed, so the pages always show the same objects.
- **The wizard first.** The wizard offers a table to one pipeline per source, so it is shot before any pipeline exists, and each pipeline reads its own table. Shooting four pipelines on one table, as the first draft did, showed a state the UI won't let you build. The demo database's seed gained `demo_orders` (240 rows) and `demo_products` (40) for that.
- **1280 wide at 1x.** The guide shows an image about 690px wide, so 1x is still sharp on a 2x screen; the 22 images are 3.1 MB, where 2x was 8.3 MB, paid again in the history on every retake.
- **Tall pages** are taken in a viewport as tall as the page, not with `fullPage`, which left the sidebar (as tall as the viewport) short of the page.
- **Waited for:** no "Loading…" text (the detail page's charts load lazily), no hover, no focus ring.
- **Not run in Docker here:** the image builds couldn't reach PyPI from inside the build in the session that made them, so they were taken from the same code run on the host (the Vite dev server, API, worker and scheduler, with both databases in Docker). The failed run's error shows the demo database's address, since DataRoute connects to the address it checked.

## Several changes in one pull request (2026-10-28)

- **Was:** one pull request per change.
- **Now:** a pull request may carry several changes, one commit per change. The user's reason: with releases cut by release-please, a release gathers several changes anyway, and pull requests grow to match.
- **What keeps the changelog right:** pull requests merge with a merge commit, never a squash, so every commit on the branch reaches `master` and release-please reads each one's type and message. A squash would collapse them into one entry under the title's type, which is why the merge rule stays.
- **The cost, accepted:** a larger review, and changes that can no longer be reverted or held back one by one (a problem in one blocks the others on the branch).

## CI runs only the jobs a pull request can affect (2026-10-29)

- **Was:** every job on every pull request, so a docs-only or `web/`-only change waited on the engine suite (about 8 minutes) and the e2e stack. Issue #111.
- **Now:** a `changes` job diffs the pull request's merge commit against its first parent (the base) and sets one output per job; each job runs with `needs: changes` and `if: !cancelled() && <its output> != 'false'`. Settled with the user:
  - a `git diff` in the workflow, not `dorny/paths-filter`: no third-party action;
  - a push to `master` runs every job, so `master`'s status covers everything a release is cut from.
- **The paths:** `engine` runs for `engine/**`, the SPA's `*.contract.json` and release-please's two files (its tests read them); `azure-sql` and `images` for `engine/**`; `web` for `web/**`; `docs` for `docs/site/**`; `e2e` for `engine/**` and `web/**`. `ci.yml`, `.github/rulesets/**` and `docker-compose*.yml` run every job. The decision records, the root files and `README.md` run none.
- **It fails open:** a failed or broken `changes` job leaves its outputs empty, which isn't `'false'`, so every job runs.
- **Required checks:** a job skipped by its `if:` is meant to count as passing a required check. Not confirmed from GitHub's documentation (docs.github.com was out of the session's network); to check on the first pull request that skips a job. The ruleset now lists `docs` too, which it had missed since the job was added.

## Copilot reviews every pull request (2026-10-29)

- **Why:** the user wanted a second reviewer on the code Claude writes. GitHub Copilot code review is turned on for the repository by the user, in GitHub's settings. GitHub runs it itself, as the `copilot-pull-request-reviewer` check on Actions; nothing in `ci.yml` starts it, and it is no merge gate.
- **What it reads:** `.github/copilot-instructions.md`, a short list of what to flag first (data loss, security, drift), with the CLAUDE.md files named as the source. It summarizes; it doesn't copy them, so the root CLAUDE.md pairs it with the rules it summarizes.
- **Not confirmed** (docs.github.com was out of the session's network): which custom instruction paths Copilot code review reads, how much of the file, whether it follows links to the CLAUDE.md files, and whether it only comments or can also approve. Check on the first pull requests it reviews.
- **Seen on its first review (#152):** a review in the `COMMENTED` state, headed "Approval recommended", with a summary of the changes; never an approval, so it adds none toward required approvals. Whether it reads `.github/copilot-instructions.md` as guidance is still open: that file was the pull request's own diff.

## Wait for the new page after a navigation click (2026-11-03)

- **What happened:** issue #151. `cloud-credentials.spec.ts` failed once in CI (run 40925118988, on #149) and passed on a re-run of the same commit. It had filled the new credential's form, and "Add credential" stayed disabled until the timeout.
- **The cause, found by reading the code:** the failed run's artifact couldn't be downloaded here, since the session's network policy refused the artifact's storage host.
  - `BrowserRouter` (react-router 7.16) applies each location change inside `React.startTransition`. The URL changes at once, but the old page stays on screen until the new one has rendered, and a transition may yield to other work first.
  - The spec clicked "+ New cloud credential" on the Organization page and at once filled `textbox "Name"`. The Organization page has its own Name field (the organization's), so in that window the locator found and filled it.
  - The new form then rendered with an empty Name, so its "Add credential" stayed disabled.
- **The fix:** wait for the new page's `h1` before filling, as every other spec already did after a navigation click (`/New role/`, `/New API key/`). The other specs were checked: each waits for something only the new page has before acting on it.


## The changelog and version in the guide (2026-11-04)

- **Asked for:** issue #150. A reader of the guide couldn't tell which release it describes, and the release notes were only on GitHub.
- **The version** in the top bar is read from `engine/pyproject.toml` when the guide builds (`.vitepress/config.mts`), never written into `docs/site/`: the version lives in one place, and the guide is published from each release's tag, so it is that tag's version. The build fails if the file has no version line.
- **The changelog** is a page that includes `CHANGELOG.md` (`<!--@include: ../../CHANGELOG.md-->`), written by release-please, so it is never a second copy. Its links go to the repository's commits and issues, which a reader without access to the private repository can't open; the Releases links on `deployment.md` already did.
- **CI's `docs` job also runs for `CHANGELOG.md` and `engine/pyproject.toml`.** Both change only in the release pull request, and VitePress compiles the included changelog through Vue, so a commit message with `<name>` in it would fail the build. Without the paths it would fail at publish, after the release is tagged; with them, it fails the release pull request.
- **Not now:** a version picker for older releases. Pages serves one site, so it would mean building every tag into one deployment; the user chose to leave it.

## The guide's width on desktop (2026-11-04)

- **Asked for:** issue #150, widen the guide's text on desktop. The default theme (VitePress 1.6.4) caps the column at 688px beside the outline and the layout at 1440px.
- **Measured first, which changed the choice.** At 688px a paragraph already runs about 91 characters a line (85 at 1280, where the column is 624px). Widening the prose to 960px, the first choice, would have given about 127; the usual limit is about 80 (general practice, not something measured here). What didn't fit was tables and code: Configuration's settings table needs 854px, the Metrics table 869px, the probes table 717px, and code blocks up to 1611px. The user then chose to widen only those.
- **Now** (`.vitepress/theme/`, the default theme plus `wide.css`): the column is 960px where the screen has room, prose (each top-level element but tables and code blocks) stays at 688px, code blocks take the whole column so their edges line up, and a table as much as its columns need. The layout cap is `clamp(1440px, 100vw, 1616px)`: the theme's calcs from its 1440px breakpoint up assume the cap is never above the viewport, so between 1440px and 1616px it is the viewport.
- **The widths**, measured in Chromium on `using`, `configuration`, `deployment` and `running-locally`:

  | Screen | Column | Prose | Tables that still scroll |
  |---|---|---|---|
  | 1280 | 624 (unchanged: the outline takes the rest) | 624, about 85 a line | Configuration's, the probes and the metrics |
  | 1440 | 784 | 688, about 91 | Configuration's and the metrics |
  | 1920 | 960 | 688, about 91 | none |

  No page scrolls sideways at any width; at 390px nothing changed.
- **Screenshots stay at the prose width,** so the 1280px images at 1x stay as sharp as before; at 960px a 2x screen would have scaled them up by half.
- **Not widened:** a code block inside a list item (the steps in `cloud-sign-in.md`) keeps the item's width and scrolls, as before.

## The guide read against the code (2026-11-04)

The last part of issue #150: `using.md`, `connectors.md` and `cloud-sign-in.md` read claim by claim against the code (permissions, throttling, retry and settle values, CSV options, host lists, defaults). The other pages were checked in #181.

- **Wrong or behind, fixed:** the audit log list left out cloud credentials; API keys "never hold" permissions to manage the organization and cloud credentials too, not only users, roles and keys; the permission quoted in the Edit row lacked "and create schemas"; "Send test" and "Addresses" named buttons that are icons now (#186); and `cloud-sign-in.md` said the API needs AWS STS only to assume a role, where **Test sign-in** always calls `GetCallerIdentity`.
- **Flow:** the Blob Storage source's notes were one table cell of about 1,000 words. They are a section of their own, "Reading Blob Storage", grouped under what it reads, its file settings, sign-in, how a run reads, finding new files, columns and Delta tables, with the wording kept; the table's cell says what it reads and links there.

## One way to build an API test client (2026-11-05)

Issue #106, from the 2026-10-27 audit.

- **Was:** the rule said to build API test clients only with `new_client`, never `TestClient(...)` by hand, but four files had to: `test_csrf.py` (no CSRF header, what a cross-site form sends), `test_api_keys.py` (no session and no header, the key alone), `test_api_key_addresses.py` (a set client address, and an app behind uvicorn's proxy-headers middleware or with its own rate limit) and `test_probes.py` (an app on an unreachable database, and requests with no header).
- **Decided with the user:** extend the fixture rather than name an exception. `new_client(csrf=False, client=(host, port), app=…)` covers all four, which use it now; the fixture is the one place a `TestClient` is built, so every client gets the same https base URL. The probe clients take `csrf=False`, as they sent no header before: one of them counts the CSRF refusal.

## The e2e job runs on ubuntu-24.04 (2026-11-07)

- **What broke:** `ubuntu-latest` moved to Ubuntu 26.04 between `master`'s run at 00:50 UTC and #198's at 12:35. `npx playwright install --with-deps chromium` then failed before any spec ran: "Playwright does not support chromium on ubuntu26.04-x64" (`@playwright/test` 1.56.1). Every other job passed on the new image.
- **Now:** the `e2e` job alone is pinned to `ubuntu-24.04`, the image it last passed on. `@playwright/test` stays pinned exactly, as `web/CLAUDE.md` requires, and so does the Chromium build tied to it.
- **Undo when:** a Playwright upgrade that supports 26.04 lands. Move `e2e` back to `ubuntu-latest` in the same change, and check that the local and screenshot runs still find a matching browser.
- **Undone** by the Playwright 1.64.1 upgrade: "Playwright 1.64.1, and the e2e job back on ubuntu-latest (2026-11-07)", below.

## Playwright 1.64.1, and the e2e job back on ubuntu-latest (2026-11-07)

- **Why:** the `e2e` job was pinned to `ubuntu-24.04` because `@playwright/test` 1.56.1 has no Chromium for Ubuntu 26.04 (above).
- **Version:** the first release whose platform table maps `ubuntu26.04-x64` to a Chromium build and to system packages for `--with-deps` is 1.62; we checked 1.58.2, 1.60.0, 1.62.1, 1.63.0, 1.64.1 and 1.65.0 in each `playwright-core`'s source. 1.64.1 (October 14) rather than 1.65.0, which was two days old. It is pinned exactly, as `web/CLAUDE.md` requires; its Chromium is build 1248 (Chrome for Testing 156).
- **What else moved:** Playwright now needs Node 20 or later (CI's `e2e` job runs 22), and it dropped its nested optional `fsevents`, which only macOS used.
- **Now:** `e2e` runs on `ubuntu-latest` again, like every other job.
- **Checked locally:** all 23 specs pass and the screenshot spec loads. The sandbox can't download build 1248, so the local run used its pre-installed build 1243 through `executablePath`; CI's run is the first on build 1248 and on 26.04. On a developer machine, `npx playwright install chromium` after `npm ci` fetches the matching build, as the README says.

## The changelog page shows commit text as written (2026-11-09)

- **Found:** the release PR for 0.17.0 failed CI's `docs` job: `changelog.md (12:17): Element is missing end tag.` The rename's `BREAKING CHANGE:` footer named `FERRYMAN_SECRET_<NAME>`, release-please copied it into `CHANGELOG.md`, and the guide includes that file, so Vue read `<NAME>` as an element (as with `<name>` on 2026-10-28). The release would have failed the same way publishing the guide.
- **Not fixable at the source:** the commit was on `master`, and release-please rewrites `CHANGELOG.md` on its branch each time it updates the PR.
- **Fixed in the guide:** on the changelog page only, markdown-it's `html_inline` and `html_block` render their text escaped (`.vitepress/config.mts`), since a commit message is text, never markup. Other pages keep HTML.
- **Checked:** the guide built from the release branch's `CHANGELOG.md` failed before the change and builds after it, showing `FERRYMAN_SECRET_&lt;NAME&gt;`; it builds from `master`'s too.

## A release's notes list its images (2026-11-10)

- **Why:** the user expected a release to carry the built images, and found only source archives on its page. The images were published all along, to `ghcr.io`, which the release's page never mentioned.
- **What can't change:** the "Source code" archives are GitHub's own, made for every tag; no workflow uploads them and none can remove them.
- **Chosen with the user:** list the images in the release's notes, over attaching `docker save` archives as release files. The archives would be a second copy of each image, hundreds of megabytes a release (not measured), useful only where `ghcr.io` can't be reached, which no deployment here has asked for.
- **How:** `release-notes` in `release.yml` runs after all four `images` legs succeed, reads each image's digest from the registry (`docker buildx imagetools inspect`, so it is the digest of what was pushed, whichever leg pushed it) and appends a table and the pull commands to the release's body with `gh release edit`. A run started again finds the heading and adds nothing. A failure here leaves the release and its images as they are and the run red.
- **Not checked here:** the job has never run; it runs only on a release. Its script was run with `gh` and `docker` stubbed, and the YAML parses. That `--format '{{.Manifest.Digest}}'` prints the digest is from buildx's documentation, not tried against the registry: the script fails, naming the image, on anything that isn't a `sha256:` digest. Whether the packages are public, so that the pull commands work without signing in, is a setting of the organization's packages, not seen from here.

## CI and the images install with `--locked` (2026-11-11)

- **Found in** the project review (#294): CI and the three engine images ran `uv sync --frozen`, which installs `uv.lock` as it is and never checks it against `pyproject.toml` (uv's documented behavior, not re-tested here). A pull request that changed a bound without running `uv lock` passed every job, and the release workflow's `lock` job then re-locked on the release branch under "chore: lock the release's version": a dependency change no pull request showed.
- **Now** `uv sync --locked` in CI and the Dockerfiles, and `uv run --locked` in the `azure-sql` job, which used neither flag and resolved on its own. A stale lock fails the job.
- **The `lock` job** fails unless its `uv lock` changed exactly one line, the project's version.
- **The release PR's first run fails by design,** as it already did on `tests/test_version.py`: release-please bumps `pyproject.toml`, and the lock agrees only after the `lock` job's push.
- **Checked here:** `uv lock --check` and `uv sync --locked --dry-run` pass on this commit. The image builds were not run (no Docker); CI's `images`, `azure-sql` and `e2e` jobs build all three.

## The path filters: package files and renames (2026-11-11)

- **Found in** the project review (#295), the same class as #111. `engine/tests/test_version.py` reads `web/package.json` and `web/package-lock.json`, which the `engine` job's paths didn't list: a `web/`-only pull request that broke that test skipped `engine`, went green, and failed first on `master`. Both files are in the filter now.
- **Renames.** `git diff --name-only` lists a renamed file under its new path only (checked here: moving `a/f` to `b/f` lists `b/f`), so moving a file out of a directory skipped that directory's job. `--no-renames` lists both paths.
- **Not done:** a test that finds every path outside `engine/` the engine's tests read and compares them with the filter. Suggested in the issue; the two known files are covered, the next one is not.

## A job that lints the workflows (2026-11-11)

- **Found in** the project review (#300): a pull request touching only `release.yml`, `docs.yml` or `.githooks/pre-push` matched no job's paths and ran no check, and nothing linted the workflows. The release workflow's mistakes showed in real releases (above).
- **`workflows`** runs on every pull request and push, with no path filter (seconds, no Docker): `actionlint` over every workflow, which runs `shellcheck` on each `run:` block, and `shellcheck` over `web/check-image.sh` and the pre-push hook. Both come through `uvx` from their PyPI wheels (`actionlint-py`, `shellcheck-py`), pinned, since uv is already pinned in CI and the same two commands run on a laptop.
- **What it found on its first run here:** one unused loop variable in the e2e job's wait. `shellcheck` on the scripts runs at `--severity=warning`: its one info, that `cleanup` in `check-image.sh` is never called, is about a function called by `trap`.
- **CI has seven jobs now;** `workflows` is never skipped.
- **Not done:** moving the `release-notes` script into a file with a stubbed test. actionlint and shellcheck check its syntax and expressions, not what it writes.
- **Checked here:** both commands pass on this commit with those versions. The job itself first runs on this pull request.

## The compose stack publishes its ports on loopback only (2026-11-11)

- **Found in** the project review (#301), by reading: `"55432:5432"` with no address binds every interface, so `docker compose up` on a shared network offered the control-plane Postgres (`postgres`/`pg`), the API, the SPA with its documented admin password and SQL Server to that network. From there someone could sign in and have the developer's machine connect wherever it can reach.
- **Now** each published port is `127.0.0.1:…`, in `docker-compose.yml` and the e2e override. The guide says so, and how to change it.
- **Not run here** (no Docker). The e2e job reaches the stack at `localhost:5180`; it runs on this pull request, since a compose file is one of CI's shared paths.

## A release publishes only after CI, and can be finished by hand (2026-11-11)

- **Found in** the project review (#292, #293), by reading the workflows. `release.yml` and `ci.yml` both started on the push that merged the release PR and ran apart, so the tag, the images and the guide were published whatever CI said about that commit. And once the tag existed the publish could not be finished: `docs` ran beside `images`, a failed image leg left three of four images pushed with `X.Y` and `latest` already moved to them, and "Re-run all jobs" re-ran release-please, which then reported no release and skipped everything.
- **`ci` waits** for the released commit's own `CI` run (`gh run list --workflow ci.yml --commit`, polled; `actions: read`) and fails unless it concluded `success`. `images` needs it. Polling, not calling `ci.yml` again: the run already exists, and a second one would double the cost of every release.
- **A `master` run is never superseded.** `ci.yml`'s concurrency group was `ci-<ref>` with `cancel-in-progress`, so a second merge canceled the first commit's run, and a group also cancels a run waiting behind another whatever that setting. On `master` the group is the commit's SHA.
- **Still made before CI passes:** the tag and the GitHub Release, by release-please in its first job. What waits is everything people pull or read. A red CI leaves a release with no images; fix forward with a new release, or run CI again and then this workflow's failed jobs.
- **`promote`** moves `X.Y` and `latest` with `docker buildx imagetools create`, after all four `X.Y.Z` images are pushed. `docs` and `release-notes` need `images` too.
- **A run by hand** (`workflow_dispatch`, input `tag`) publishes an existing release again: images, notes, guide. It checks the tag's shape and that the release exists, skips release-please, and moves `X.Y` and `latest` only when the tag is the newest release, so publishing an older one again never moves them back.
- **`!cancelled()` on every publishing job:** a job whose chain holds a skipped job is skipped, and release-please is skipped in a run by hand. Each names the results it needs instead, as `ci.yml`'s jobs do.
- **Timeouts** on `release-please` and `lock`, which had none (six hours by default, with the next release queued behind them).
- **Not done:** failing when `RELEASE_PLEASE_TOKEN` is unset. Without it the release PR gets no checks, but its merge commit's run on `master` is now what the publish waits for. Whether the secret is set can't be read from here.
- **Checked here:** actionlint and shellcheck pass. The three scripts were taken out of the YAML and run with `gh` and `docker` stubbed: the wait through not started, queued, running, success, failure, a canceled run followed by a newer one, and never finishing; the tag check with the newest release, an older one, a missing one and two malformed tags; the promote commands. **Not checked:** the workflow itself. The job graph's conditions (`!cancelled()` with a skipped release-please, `needs.ci.result == 'skipped'`), the registry calls and `gh run list` under the workflow's token first run in the next release, or in a run by hand for `v0.20.0`, which would rebuild that release's images.
- **Review of #340 (Copilot), four findings, all taken:**
  - The wait looked up CI by the run's own commit, and a run by hand skipped it. But the tag is made before CI finishes, so a run by hand could publish a commit that failed; and a release run that waited behind another finds the release PR an earlier push merged, whose commit is not its own. `release` now resolves the tag to its commit, and `ci` waits on that commit for both triggers. A run by hand with no CI run on `master` for the commit fails at once: run that commit's CI again first.
  - Whether a release is the newest was asked once, early, and kept when failed jobs were run again later, so an old run could move `latest` back. `promote` asks as its first step.
  - There is one Pages site, so the guide is published only for the newest release (`promote`'s answer); an older release published again gets its images and notes.
  - The notes kept their first list of digests when a release was published again. The section, always the last, is written again each time.
  - The four scripts were run again with stubs: the wait by hand with no run and with a canceled one, the newest-release check both ways, and the notes written twice with different digests (one section, the new digests, nothing else changed).
- **amd64 only** (#306): the guide now says so. arm64 waits on checking that `msodbcsql18` installs there.

## The guide's heading links are checked, and the release-notes job has run (2026-11-11)

- **From the project review (#305).** Two links in the guide went to `connectors.md#when-the-source-s-columns-change`. VitePress makes that id; GitHub's slug for "When the source's columns change" drops the apostrophe (its known rule, not opened in a browser), so on GitHub, where the README sends readers, both opened the page at its top. The heading is now "When source columns change", which both write alike.
- **Nothing checked anchors** on the site either: VitePress fails a build on a link to a missing page and reads no fragment. `docs/site/check-anchors.mjs` runs after `vitepress build` (`npm run build`), so CI's `docs` job and a publish both fail on a link to a heading its page doesn't have. Tried here with the two links pointed at the new id before the heading was renamed: both were reported.
- **The `release-notes` job has run:** for v0.20.0, whose release page shows the "Container images" section with four digests and the pull commands. The section above that calls it never run and its digest format untried is settled by that. Still unchecked: whether the pull commands work signed out (the packages' visibility).
- **The guide says "organization"** where it said the seed script creates "one tenant".
- **Still open, not answerable from here:** whether a job skipped by `if:` satisfies a required check, which needs the ruleset applied; whether Copilot reads `.github/copilot-instructions.md`; whether the ruleset can now be applied (`.github/rulesets/README.md` still says it can't; the call needs the owner's token). Also undecided: whether the seed script's member should be optional, and the SQL Server password in `docker-compose.yml`, which keeps the old product name because an existing `mssqldata` volume was created with it.

## The e2e job no longer fails when Ubuntu's archive can't be reached (2026-11-11)

- **What happened:** on #340 the `e2e` job passed at 13:47 UTC and then failed five times over two and a half hours (14:07 to 16:39), each after about eleven minutes and before any spec ran. In the two logs read, `npx playwright install --with-deps chromium` ran `apt-get`, the runner could not resolve `azure.archive.ubuntu.com`, `archive.ubuntu.com` or `security.ubuntu.com` (it resolved `packages.microsoft.com` in the same command), apt retried each package for twenty seconds a mirror, and the step exited 100. The commit in between changed only `release.yml` and two documents. The three names resolved from another network during the failures, so the fault was the runners' and not ours to fix; why, I don't know.
- **What it was fetching:** nine font packages (`fonts-freefont-ttf`, `fonts-ipafont-gothic`, `fonts-tlwg-loma-otf`, `fonts-unifont`, `fonts-wqy-zenhei` and four `xfonts-*`). The same log lists every library Chromium links against as already installed on the runner image. No spec compares screenshots (the guide's screenshot script is not run in CI), and the app's text is Latin in fonts the page loads itself.
- **Now** the browser and its system packages are two steps. `playwright install chromium` downloads the browser and still fails the job if it can't. `playwright install-deps chromium` is given three minutes and, if it fails or runs out, leaves a warning on the run and the specs go ahead on what the runner has.
- **What this gives up:** on a runner image that lacks a library Chromium needs, with the archive unreachable at the same time, the job fails at the first spec's browser launch, not at install. The message names the missing library either way.
- **Not changed:** no retries of specs, and no retry loop around apt: the wait was already ten minutes of apt's own.
- **Checked here:** `npx playwright install-deps --help` and `--dry-run` (the command exists in the pinned version), actionlint and shellcheck. The fallback itself first runs in CI: on this push if the runners still can't resolve the archive, otherwise the next time they can't.

## Actions are pinned to commits (2026-11-14)

- **Found in** the project review (#296): ten of the eleven actions were named by a moving major tag (`actions/checkout@v7`), and `setup-uv` by a version tag. A tag is a name its owner, or whoever takes over the owner's account, can point at other code; the release workflow runs with `contents: write`, `packages: write` and `id-token: write`, so whatever a tag names can publish images and the guide as this project.
- **Now** every `uses:` names a full commit, with the version it was in a trailing comment (`actions/checkout@3d3c42e… # v7.0.1`), which is the form Dependabot rewrites when it proposes a bump (#297). The reusable `./.github/workflows/docs.yml` is this repository's own file and has no pin.
- **Each commit is what its tag named on 2026-11-14**, read with `git ls-remote --tags` from the action's own repository, the major tag and its newest version tag agreeing. `release-please-action`'s `v5` is an annotated tag; the pin is the commit it points to, which is also `v5.0.0`.
- **The `workflows` job fails** on a `uses:` that is not a local path or `@<40 hex> # v…`, so a new action can't arrive by tag. Tried here with a line put back to `@v7`: reported.
- **What a pin does not do:** it does not vet the pinned code, and an action that itself downloads a tool at run time (`setup-uv`, `setup-node`, `setup-buildx-action`) still fetches whatever that tool's release is.
- **Checked here:** actionlint passes. The pinned commits first run on this pull request (`ci.yml`); `release.yml` and `docs.yml` first run with them at the next release.

## Dependabot, a weekly audit and a scan of each release's images (2026-11-14)

- **Found in** the project review (#297): nothing proposed a dependency update or said when a dependency had a known vulnerability. On the day this was written `npm audit --omit=dev` in `web/` reported react-router 7.16.0 for five advisories, one of them high; it is updated in the same pull request.
- **Dependabot** (`.github/dependabot.yml`, the owner's choice over Renovate: nothing to install or host) proposes updates weekly for the engine (`uv`, `engine/uv.lock`), the SPA and the guide (`npm`), the base images' digests (`docker`) and the actions' pinned commits (`github-actions`). Minor and patch updates of one ecosystem come as one pull request; a major version comes alone, since it is the one that needs reading.
- **How an update lands under the commit rules:** its commit is `chore: …`, hidden from the changelog, and it is merged with a merge commit like any other pull request, after CI and Copilot's review. Its title is the same `chore: …` line, which the title rule forbids for our own pull requests because release-please reads the merge commit's body as a second commit; here that second commit is another hidden `chore`, so nothing shows twice. An update that fixes a vulnerability users should hear about gets a `fix` commit of its own instead, by hand, as react-router did.
- **Lines the project chose stay put:** Python 3.12, Node 22, Postgres 16 and nginx 1.28 are ignored above their patch or minor, so Dependabot moves their digests and never the line. uv's image is ignored altogether: its version is also `setup-uv`'s `version:` in four workflow jobs, which Dependabot doesn't read, and the two must match.
- **The `Audit` workflow** runs every Monday and by hand: `uv audit --locked --no-dev` over the engine's lock, every extra included since the images install them, and `npm audit --omit=dev` in `web/`. The guide has no production dependency (its site is built HTML), so it has no audit; its build tools are Dependabot's. A failed scheduled run mails the owner. `uv audit` is marked experimental in uv 0.11.29; uv is pinned, so it changes only when the pin does.
- **The release's `scan` job** runs Grype (`anchore/scan-action`) over each of the four pushed images and fails on a vulnerability rated high or critical that has a fix. Nothing waits for it: the images are pushed by then and `promote` goes ahead, because a finding in a base image is fixed by the next release, not by leaving this one half published. Grype over Trivy: Trivy's action had its tags repointed at malicious code in 2026 (my recollection, not looked up again here); both are pinned to a commit either way.
- **Not done:** scanning the published `latest` on a schedule, which is what would catch a vulnerability disclosed after a release; SARIF upload to the Security tab (code scanning is free on public repositories only); auto-merge.
- **For the owner, in the repository's settings:** Dependabot alerts and security updates are switched on there, not in this file, and Dependabot's pull requests get Copilot's review only if automatic review covers them.
- **Checked here:** actionlint over the three changed workflows; `npm audit --omit=dev` clean after the update; `uv audit`'s flags parse in 0.11.29, and it then failed to reach `api.osv.dev`, which this machine can't. Not checked: `dependabot.yml` against GitHub's validator (it shows on the repository's Dependency graph page after merge; the keys are from Dependabot's documentation as I know it, and I am not certain a `COPY --from` image or a compose file's tag is followed), the scan job (first runs at the next release), and what the first audit and the first scan find.

## The engine images' layers are cached between runs (2026-11-14)

- **From the project review (#306):** every CI run and every release built the three engine images from nothing, each installing the ODBC driver with `apt-get` and every dependency with `uv sync`.
- **Now** CI's `azure-sql` and `images` jobs and the release's `images` job build through `docker/build-push-action` with `cache-from`/`cache-to: type=gha`, one scope an image (`worker`, `scheduler`, `api`, and `web` in the release). GitHub keeps a cache per branch: a pull request reads `master`'s and writes its own, so it can't put a layer into a release, and the release reads what CI's run on the same `master` commit wrote. A cache that can't be written (`ignore-error`) never fails a build.
- **What a cached layer means:** the `apt-get` layer is reused until a line above it or the base image's digest changes, so the Debian packages and the ODBC driver in an image are as old as that layer. Dependabot moves the base digests weekly, which rebuilds it; GitHub also drops a cache unused for seven days.
- **Not cached:** the `e2e` job's `docker compose up --build` and `web/check-image.sh`, which build with the runner's own builder. Wiring compose to the Actions cache means a second compose file for CI only.
- **The guide already says** the images are `linux/amd64` only (Deployment, twice), so nothing changed there.
- **arm64 is not built, still.** What was checked on 2026-11-14: Microsoft's Debian 12 repository has `msodbcsql18` for arm64 (18.6.1.1), and `uv.lock` holds aarch64 wheels for pyodbc, pyarrow, deltalake, fastavro, psycopg2-binary, cryptography and argon2-cffi-bindings. What was not: a build, or a connection through the driver on arm64. Under QEMU on an amd64 runner the three engine builds would be slow and prove only that the image builds; GitHub's arm64 runners are free for public repositories only. Adding `platforms:` to the release without one of those is publishing an image nobody has started. Left for the owner: build it once on an arm64 runner or machine, run the SQL Server suites in it, then add the platform.
- **Checked here:** actionlint. The cache first works, or doesn't, on this pull request's CI run (a second run should show `CACHED` layers); the release's first at the next release.

## The release's lock step accepts the lock's format revision (2026-11-15)

- **What happened:** release PR #384 (0.27.2) failed `engine`, `azure-sql`, `images` and `e2e`, each at `uv sync --locked`: "The lockfile at `uv.lock` needs to be updated". Its `lock` job, which writes the new version into `uv.lock`, had refused to: "uv lock changed more than the project's version".
- **Why:** Dependabot's first engine update (#378, cryptography) wrote `uv.lock` with a newer uv than the one pinned here, and that uv writes `revision = 5` at the top of the file. uv 0.11.29 writes `revision = 3` back whenever it rewrites the lock, as it does to bump the version. So the release's diff was two lines changed, the version and the revision, and the guard allowed exactly one. Reproduced here on the release branch with uv 0.11.29, and with 0.11.32, which also writes 3.
- **The guard now reads the diff, not its size:** the lock's own `revision` line may change, and beyond it exactly one `version = "…"` line must go and one come. Tried against five diffs: the version alone and the version with the revision are accepted; a second version line (a dependency), an added wheel line, and the revision alone are refused.
- **What this leaves:** the revision flips between 5 (each Dependabot engine update) and 3 (each release) until the pinned uv writes what Dependabot's does. Both read either; `--locked` passed on master with 5. Moving the pin is the other fix, and no released uv tried here writes 5.
- **#384 itself** is repaired by the next push to `master`: the release workflow runs `lock` again on the release branch.
- **Also seen, not fixed here:** the release of 0.27.1 was red because all four `scan` jobs failed, on their first real run. The images were pushed and promoted, as designed. The web image's log lists fixable high findings in the base image's own packages (`libexpat`, `libuuid`, `pcre2`; `nginx` 1.28.2 where 1.28.3 exists): the digest-pinned base is behind its distribution's fixes, and nothing in the Dockerfiles upgrades packages. Every release will be red until that is decided.

## The lock step runs for any open release PR, and the first scan's findings (2026-11-15)

- **#385 did not repair release PR #384.** Its own record (above) said the next push to `master` would run `lock` again. It did not: the job ran only when release-please had created or updated the release PR in that run (`prs_created`), and #385 was a `ci` commit, which release-please has nothing to say about. The run after its merge finished in twenty seconds with `lock` skipped, and #384 kept its stale `uv.lock`.
- **`lock` now runs on every push that made no release,** finds the open release PR by its branch (`gh pr list --head`), and does nothing when there is none. So a lock step that failed is retried by any later push, whatever its commit type, which is also how #384 gets its lock commit: from this change's own merge.
- **The first image scan** (0.27.1) failed all four jobs. Two logs read, the web image's and the API's:
  - *Web:* fixable high findings in the base image's Alpine packages (`libexpat`, `libuuid`, `pcre2`). The base's digest is still the one its tag names, so there is no newer base to move to: the image is rebuilt less often than Alpine publishes fixes. The web image now runs `apk upgrade --no-cache` as root and goes back to the base's user (uid 101, read from the image).
  - *API:* Python dependencies, not Debian's packages. Critical: `anyio` 4.13.0, `certifi` 2026.5.20. High: `starlette` 1.2.1, `urllib3` 2.7.0, `cryptography` 48.0.0 (already 50.0.2 since #378). Medium: `pydantic-settings`, `mako`, and the base image's own `pip` and CPython.
- **I had recommended a package-upgrade step in all four Dockerfiles** before reading the API's log. That would have fixed nothing in the engine images. Corrected before any of it was written.
- **The six named packages are updated in the lock,** each to its newest release (`uv lock --upgrade-package`, with the pinned uv): anyio 4.14.2, certifi 2026.10.23, starlette 1.10.0, urllib3 2.8.0, pydantic-settings 2.16.3, mako 1.4.3. Not Dependabot's group of fourteen (#377), whose `engine` and `e2e` jobs fail for a reason not looked into; these six are what the scan names.
- **Not fixed:** the base image's `pip` (not used at run time) and the CPython findings, which are fixed only in later Python lines than 3.12. The worker's and scheduler's logs were not read; they install from the same lock.
- **Checked here:** actionlint; the engine's tests on the updated lock, 1,095 in `tests/api` and 2,296 elsewhere passing, with 33 errors that are all the CDC fixture, which builds an image and has no network on this machine (the same test errors the same way without the change). Not checked: the web image's build (no network in `docker build` here; CI's `web` job builds it and `check-image.sh` asserts it still runs unprivileged), the `lock` job, and what the next scan says.

## Two engine updates Dependabot can't make: SQLAlchemy 2.1 and FastAPI past 0.136 (2026-11-15)

- **Dependabot's engine group (#387, twelve updates, and #377 before it) failed `engine` and `e2e`.** Reproduced here from its lock; two of the twelve are the cause, each a change in behavior under a minor version.
- **SQLAlchemy 2.1** takes the `psycopg` (version 3) driver for a `postgresql://` URL, where 2.0 takes `psycopg2`. The project installs `psycopg2-binary`, and every deployment's `FERRYMAN_DB_URL` is a `postgresql://` URL: `ModuleNotFoundError: No module named 'psycopg'` from `build_engine` and the readiness probe, so nothing reaches the control plane. The connectors use psycopg2 directly (COPY, `hostaddr`, logical replication), so moving the control plane to psycopg 3 means two drivers, and naming `+psycopg2` in a URL operators write is a change to their settings or a rewrite of it in ours. Either is a migration, not a bump.
- **FastAPI after 0.136** (0.162.5 tried) no longer lists an included router's routes on `app.routes`: they sit inside `_IncludedRouter` entries. `tests/api/test_route_permissions.py` builds its table of routes from `app.routes`, found none, and four of its tests failed. The fifth, `test_every_route_declares_who_may_call_it`, passed with nothing to check: the default-deny test, satisfied by an empty list. Whoever migrates FastAPI must make that helper walk the included routers first, and check the request metrics' route template (`request.scope["route"]`) while there.
- **Both are capped** in `engine/pyproject.toml` (`sqlalchemy>=2.0,<2.1`, `fastapi>=0.136.3,<0.137`) and ignored above their patch level in `.github/dependabot.yml`, so the weekly group stops carrying them. A cap is also a hold on their fixes: SQLAlchemy 2.0 still gets patch releases (2.0.57 here); FastAPI's fixes come only in new minors, and starlette, where its request handling lives, is not capped.
- **The other ten of #387's updates are made here,** with the pinned uv: alembic 1.20.1, azure-storage-blob 12.31.1, botocore 1.44.3, hypothesis 6.170.15, psycopg2-binary 2.9.13, pyarrow 26.0.1, pyodbc 5.5.0, pytest 9.2.0, pytest-mock 3.17.0, testcontainers 4.15.0, and SQLAlchemy to 2.0.57. #387 has nothing left to propose.
- **Checked here:** the engine's tests on that lock, 1,095 in `tests/api` and 2,296 elsewhere passing, with the 33 CDC-fixture errors this machine always has (no network in `docker build`). With SQLAlchemy alone held back, the four route tests still failed, which is how FastAPI was found. Not checked: the SQL Server suites on pyodbc 5.5.0 and the CDC suites, which CI's `azure-sql` and `engine` jobs run.

## A wizard test answered a request before it was made (2026-11-15)

- **What happened:** on #388 the `web` job failed one test, `does not create from a reloaded last step until the columns are read again`, on a push that changed only the toasts, the stylesheet and three documents. It had passed on the push before.
- **Why:** the test holds the column request open and answers it by hand. It waited for "Reading the table's columns…" and then answered; but a reloaded last step says that from its first render, before the request is made (the wizard asks only once its connections and catalog have loaded). On a slow run the answer came first and went to nothing; the request went out afterwards and never came back, so Create stayed disabled until the wait timed out.
- **Now** the test waits for the request to have been made before answering it. The other three tests that answer a held request already wait for its call, or start it with a click.
- **Not a retry and not a longer wait:** the test now waits for the thing it depends on, as the testing rule says.

## The engine is linted and formatted with ruff (2026-11-16)

- **From the project review (#299):** the engine job ran only pytest, while the SPA had ESLint, Stylelint, Prettier and `tsc`. Rules in `engine/CLAUDE.md` that a tool can check were left to a reviewer's eye.
- **ruff, for both jobs,** as a dev dependency in `uv.lock`, so CI and a clone run the same version. The engine job runs `ruff check .` and `ruff format --check .` before the tests.
- **The rules** are pyflakes, pycodestyle, bugbear, pyupgrade and import sorting (`F`, `E`, `W`, `B`, `UP`, `I`). Five are off, each because it contradicts what the code does on purpose:
  - `E501`: the formatter sets line length, and a long string or comment it can't break stays.
  - `UP017` (346 places): `timezone.utc` is the form `engine/CLAUDE.md` names for timestamps.
  - `UP042` (10): enums are `str, enum.Enum`.
  - `B904` (57): an `HTTPException` raised inside an `except` is the answer to the client, not a chained error.
  - `B905` (14): `zip(strict=True)` raises where today's code truncates. Each is a behavior change to look at, not a mechanical fix.
- **`B008`** stays on, with FastAPI's `Depends`, `Query`, `Body`, `Path` and `Header` and the project's `require` named as calls that are safe in a default: it had 235 findings, all but two of them those.
- **What it found,** beyond 129 unsorted import blocks: about sixty findings, fixed by hand. Seventeen unused imports and seven unused variables in tests; typing imports that moved to `collections.abc`; a lambda closing over a loop's cursor in the SQL Server source (read at once, so not a fault, now a `partial`); two tests that passed on any exception where they meant an integrity error; duplicate and misplaced imports in three test files. No fault in shipped behavior.
- **The width is 120 columns.** Measured before choosing: the tree had 6,708 lines over 88, 2,006 over 100 and 174 over 120, and the formatter changed 27,856 lines at 88, 18,474 at 100 and 12,814 at 120. 120 is the width the code was already written to.
- **The reformat is one commit** (`style(engine): sort imports and reformat with ruff`, 193 files), with nothing else in it, and is listed in `.git-blame-ignore-revs` as the SPA's Prettier adoption is. Migrations are formatted too: one rule for the whole directory.
- **Two written rules have no ruff check,** so a test holds them (`tests/test_code_conventions.py`, the pattern of `tests/api/test_route_conventions.py`): no docstrings outside the migrations, whose header alembic writes, and never `session.query`. It found one `session.query`, in a test.
- **Coverage is measured by hand, not in CI.** Measured here: 96% of 10,879 statements, with the 33 CDC tests this machine can't run left out, so CI's figure would be higher. The run took 757 s against 492 s without it. At 96% with no threshold, a figure on every pull request would cost about half as much time again and change no decision. `pytest-cov` stays as a dev dependency, and the command is in `engine/CLAUDE.md`. Not tried: coverage's faster `sysmon` core, which might change that cost.
- **No type checker yet.** Measured: mypy with its default settings reports 248 errors in 34 files (109 `attr-defined`, 56 `union-attr`, 33 `arg-type`), pyright 278. That is triage of its own, kept out of a pull request that reformats 193 files. #299 stays open for it.
- **Checked here:** `ruff check` and `ruff format --check` pass; 3,367 tests passed after the reformat and the 33 CDC tests errored as they always do here (the wal2json image needs the network to build); the conventions test and the file it fixed passed afterwards (440). CI runs the CDC and SQL Server suites.

## The engine is type-checked with mypy (2026-11-16)

- **The second half of #299.** The engine job now runs `uv run mypy` after ruff: `src/ferryman` only, at mypy's default strictness, as a dev dependency in `uv.lock`.
- **Measured before starting:** 265 errors in 35 of 103 files; pyright reported 278. mypy was taken because it reads the same `pyproject.toml` and runs from the same lock as everything else; nothing in the findings favored one over the other.
- **104 went with two declarations that change no behavior:** psycopg2, pyodbc, botocore, pyarrow and jsonschema ship no types, so what comes from them is `Any` (`ignore_missing_imports` for those modules only), and the five connection attributes those drivers fill (`_conn`, Cosmos DB's `_client`) are annotated `Any`.
- **The other 161 were fixed where they stood,** 33 source files changed in all, by annotation and `cast`. The maintainer chose this over a baseline that would have left the connectors, where most findings were, unchecked. The source had no `assert`, no `# type: ignore` and three `cast`s before; it has no `assert` now, about forty `cast`s and one `# type: ignore[attr-defined]` (`deps.require` hangs its permissions on the function it returns, which no annotation can say).
- **The shapes, and the form each took:**
  - A value that can be `None` by its type and never is at that point: `cast`. Not `assert`, which would be a new way for shipped code to raise.
  - An attribute `connect()` sets: `Any` when the driver has no types; otherwise declared with its type and `cast(T, None)` until then (Blob Storage's `_service`), so the calls on it are still checked.
  - `rowcount` on an UPDATE's result (14 places): `Session.execute` is typed to return a plain `Result`, so one helper holds the one cast, `db.session.rows_changed`.
  - A function that returns its argument's kind (`_utc`, `_as_utc`): two `@overload`s.
  - A loop over `itertools.count` that returns from inside (`_kept_name`, three copies): a `while True` with its own counter, which mypy can see never falls through.
- **One finding was a fault.** `alerts._deliver` reads its delivery again after rolling back an unexpected error and then used it without looking: a delivery deleted meanwhile raised `AttributeError` out of the dispatcher's pass. It now returns, as it does when the first read finds none. The change is the same guard four lines above it. Copilot's review of #398 asked for a test, added there: the send deletes its own delivery and fails, and the delivery after it in the pass is still sent. It fails with `AttributeError` without the guard.
- **Changes that are not annotations, each the same at runtime:** `scheduler.service.observe_queue` builds its counts with a comprehension instead of `dict(rows)`; `places.others_writing` passes a tuple where it passed a list to a function that only measures and zips it; `cloud.sign_in_problem` names its `None` case instead of looking `None` up in a dict; `alerts._retry_after` reads the header without building an empty dict first.
- **Not checked by mypy:** the tests, the migrations and `scripts/`; and function bodies with no annotations at all, which default strictness skips (it says so for five). Tightening either is its own change.

## The ruleset is no longer blocked by the plan (2026-11-16)

- **Found in** the codebase audit: `CLAUDE.md`, the pre-push hook and `.github/rulesets/README.md` still said branch protection needs a paid plan. The account has had one since the guide went on GitHub Pages (2026-10-28), and a read of the repository's rulesets now answers an empty list where it answered 403.
- **Now** the three say the ruleset is ready and not applied, and that applying it is the owner's step.
- **Not done:** nobody has applied `master.json`.
- **Checked against GitHub's documentation the same day:** rulesets cover private repositories on Pro, Team and Enterprise Cloud; a job skipped by its `if:` "will report its status as Success" and doesn't block a required check, which answers the open question above (a workflow skipped by a path filter stays pending, which is not how `ci.yml` skips); and the REST reference says `evaluate` "is only available with GitHub Enterprise", so the dry run the rulesets README suggested is probably not open to this repository. Which plan the organization is on could not be read from the session.

## The guide's diagrams are inline SVG (2026-11-18)

- **Asked for:** the maintainer, to clean up "How it works" on the guide's overview, an ASCII sketch of the parts, and show the actual workflow better.
- **Chosen by the maintainer, of three:** hand-drawn SVG, over Mermaid (`vitepress-plugin-mermaid`: easy to edit and rendered by GitHub too, but a new dependency, a large client-side script, a generic look and little say over the layout) and a tidier ASCII sketch. What it shows, also theirs: the system, and a run's journey; a third figure for the data path alone was left out, its staging and merge being steps of the run.
- **Now** (`docs/site/index.md`, `.vitepress/theme/diagram.css`): each figure is an `<svg>` in the page inside `figure.diagram`, drawn with classes that take the theme's own variables (`--vp-c-bg-soft`, `--vp-c-brand-1`, the `success`, `warning` and `danger` sets), so it follows light and dark with no second copy; it is named by its `<title>` and described in full by its `<desc>` (`role="img"`, `aria-labelledby`), and the prose around it still says what it shows. Arrowheads are markers whose ids carry the figure's prefix (`sys-`, `run-`): two figures on one page share an id space.
- **Width:** a figure takes the column as tables and code do (`wide.css` now leaves `figure.diagram` out of the prose cap), up to its drawn size (920px and 904px) and never below four fifths of it: drawn at 12px, words would be 6px on a phone at the column's width, so below that the figure scrolls inside its frame. Measured in Chromium: 784px at 1440 (the column), scrolling at 1024 (624px column) and 390; the page itself scrolls at none, and no errors.
- **The run's figure** follows the code, not the old sentence: a failure can end any step from `CLAIMED` on (the config checks run before `connect()`), a retry is a new run (`scheduler._try_insert_run`, `attempt` + 1), and `SUCCEEDED`'s caption says the place a read reached is kept, not that the next run carries on from it, which a full load never does.
- **The README** links to the section and stays without a copy of it, as `CLAUDE.md` has it.

## End-to-end specs for the flows that had none (2026-11-18)

- **Asked for:** #283, from the 2026-11-11 review: alerts, the audit log, the runs page, saving a pipeline edit, passwords, renaming the organization, rotating an API key, and editing and deleting a role had no spec. Done next, after the Harbor refresh rebuilt most of those pages on unit tests and Chromium checks alone.
- **Now** nine specs, one per flow, set up through the API as the others are: `alerts`, `audit`, `runs`, `pipeline-edit`, `passwords` (two), `organization`, and one each added to `api-keys` and `admin`. The whole suite, 36 specs, passed against a local stack (the API, worker and scheduler on Postgres, the demo database, Vite).
- **Alerts are checked up to the send, not past it.** A webhook is https only and never a private address (`alerts.check_url`), so nothing in the compose stack can take one, and a spec that posted to a real outside host would make CI depend on it. The channel points at a `.invalid` name (RFC 2606: it never resolves); the spec checks the channel, the test's answer ("Could not reach the webhook"), the test listed as Not delivered, and a real failure's alert listed with its pipeline. A delivery that arrives is not covered; it would need a receiver with a public certificate in the stack.
- **A run that fails on purpose** (`createFailingPipeline`): the pipeline is made as any other, then its source is given a wrong password, so a run is refused when it connects. With `max_retries: 0` it fails for good and raises the alert; with one retry an hour away, the retry waits queued, which is the run the runs spec cancels: a run in flight on the demo table ends in seconds, too soon to cancel reliably.
- **Shared state is left as found.** The organization spec renames the one organization and puts the name back in a `finally`; the password specs change the passwords of users they make, never the seeded admin's or member's, which every other spec signs in with.

## Open questions from #305, answered where they can be (2026-11-18)

- **The release's notes list their images.** "A release's notes list its images (2026-11-10)" said the `release-notes` job had never run and its digest format was untried. It has run on every release since: v0.20.0 (2026-11-11) and v0.29.4 (2026-11-18) both carry the "Container images" section, four `sha256:` digests and the pull commands, read from the releases through the API.
- **The images pull signed out.** Asked of ghcr.io with an anonymous token on 2026-11-18, the manifest of each of the four 0.29.4 images answers 200: the packages are public, and the release notes' pull commands work for anyone.
- **The anchor #305 named is fixed:** the heading is "When source columns change", its two links match, and the `docs` build runs `check-anchors.mjs` over the built pages, so a dead anchor fails the job.
- **The guide's last "tenant"s were in `limits.md`** (an expiring key's alert, and one organization per deployment): now "organization", as the rule asks of user-facing text. The two "(tenant) ID"s left are Microsoft Entra's own name for a directory, and `/tenant` in the Cosmos DB section is an example partition key path; both stay.
- **Still open, unchanged:** whether a job skipped by `if:` satisfies a required check, which needs the ruleset applied (the owner's step); whether Copilot reads `.github/copilot-instructions.md`, which nothing here shows either way; whether the seed script's member should be optional; and the SQL Server password in `docker-compose.yml`, kept because an existing `mssqldata` volume was created with it. Each needs the maintainer.

## The guide's examples name the release it was built from (2026-11-19)

- **Found by the adoption review (#429):** the Deployment page's `.env` example and its key-generating command said `0.21.0` while the product was at 0.29.5. Nothing moved them: release-please bumps only `engine/pyproject.toml`, and the rule is that the version is written nowhere else. Someone copying the block installed a release eight minors old.
- **The pages say `X.Y.Z`**, as `.env.example` already did, so they read as a placeholder on GitHub, where the README sends people.
- **The build fills it in.** A markdown-it rule in `.vitepress/config.mts` replaces `FERRYMAN_VERSION=X.Y.Z` and `ferryman-api:X.Y.Z` in a page's source with the version it already reads from `engine/pyproject.toml`. The guide is published from each release's tag, so the published example names that release. Only those two shapes are replaced: `X.Y.Z` in prose ("tagged `vX.Y.Z`") is meant.
- **Checked** by building the guide at 0.29.5: the rendered page showed `FERRYMAN_VERSION=0.29.5` and `ferryman-api:0.29.5`, and its prose kept `X.Y.Z`. No test holds it; a third shape of example would need the pattern widened.

## One set of tests every destination must pass (2026-11-19)

- **Why** (#434): each destination had its own test file, written one connector at a time, so a rule learned on one reached the others only if someone remembered it. The project review found the same faults connector by connector, and Snowflake (#423) is next. Built before Snowflake, on the maintainer's order, so Snowflake is written against it.
- **How:** `tests/connectors/test_destination_contract.py` runs each case against PostgreSQL, SQL Server and Delta, through an adapter per destination that connects one and reads its table back (rows, columns, the rows marked deleted, a row's `_extracted_at`, values as the database renders them, the staging tables left). Where a destination differs on purpose, `OUTCOMES` names how and why, and the case reads it; a skip would hide the difference. One case fails when a registered destination has no adapter.
- **What it holds today:** dedup on the key under `MERGE`, `APPEND` and a retry; the newest row of a key in a batch; `REPLACE`; a row read again unchanged isn't written; keys differing only in case or trailing spaces (SQL Server makes `a` and `a ` one key, as `limits.md` says); `HARD_DELETE`, `SOFT_DELETE` and a row coming back; the empty-snapshot guard; the curated columns; a column added, widened and lost; Ferryman's reserved names; names that need quoting; the empty string apart from NULL and a character outside the basic plane; a numeric's declared digits; NaN and the infinities; a zoned timestamp's instant and microseconds; JSON; arrays; binary; U+0000; a value that doesn't fit; what `lossy_columns` says against what is written (#264); nothing in the final table before the merge; a stale staging table cleaned up.
- **What it found on its first run:**
  - **PostgreSQL named the value** in a COPY failure (`invalid input syntax for type integer: "…"`), which became the run's headline and so its alert. It now raises a configuration error naming the column, as SQL Server and Delta do.
  - **Delta takes a space, a dot and a quote in a column name**, measured; the review had assumed it refuses them. Its table name follows its folder rules, which refuse a space, as the guide says.
  - **SQL Server retried NaN and the infinities for ever.** Its `float` holds none of them, and the failed conversion (error 8114) arrives as a `ProgrammingError`, which the handler that names the column didn't catch: the run was FAILED and retried, each retry failing alike. Both errors are now handled alike, and the run stops as a configuration error naming the column.
  - **PostgreSQL drops U+0000** from text, as its rule says (its text can't hold it); SQL Server and Delta keep it. Both outcomes are in `OUTCOMES`, and `limits.md` says so.
  - SQL Server's configuration error is raised inside its `except` without `from None`, so the stored traceback prints the driver's message, value included. That is within the rule as written: only the headline leaves Ferryman (`alerts.headline`), and the case checks the headline. Left as is, noted here.
- **Not yet:** the source half; names at the length limit; `cancel`. The existing per-connector tests stay where they are: a case moves here only when it holds for every destination.
- **Run time:** about 40 to 80 seconds more in the `engine` job (100 cases), measured locally.

## One set of tests every source must pass (2026-11-20)

- **Why** (#434, the source half): as with the destinations, each source's rules lived in its own test file, and a rule learned on one reached the others only if someone remembered it.
- **How:** `tests/connectors/test_source_contract.py` runs each case as a real run, through `RunExecutor` on the SQLite control plane, against PostgreSQL, SQL Server, a Delta table, a Blob Storage folder of files and Cosmos DB, with a destination that only records what it is handed. A real run, not the source called directly, so the executor's own state, watermark, checkpoint and capped-read position are what is tested; a driver imitating them would drift from them. An adapter per source makes and changes its data. Where a source differs on purpose, `OUTCOMES` names how and why (rows at the watermark, rows with no cursor value, how a capped read stops), and the case reads it. One case fails when a registered source has no adapter.
- **What is real and what is faked:** PostgreSQL, its CDC (wal2json) and SQL Server are real servers. A Delta table is real, on the local disk, read by delta-rs; Azurite can't read a table's changes. The Blob Storage service and the Cosmos DB client are the fakes their own tests use, imported from those files: they prove what the connector does with a service's answers, not the service.
- **What it holds today:** what a read hands on is what `discover` said, each value of the Python type its canonical type names; an `INCREMENTAL` read reads each row past its watermark, under `MERGE` and `APPEND`, across three runs; a capped read reads every row once and ends, or is refused as a configuration error naming why; a change read's records, applied in order, give the source's table after an insert, an update, a delete and a key change, and a source without one refuses it as a configuration error; a failed read's headline carries no value.
- **What it found on its first run:**
  - **Four sources named the watermark** in the error of a run whose cursor column could no longer take it (as after the column's type changed): PostgreSQL's `invalid input syntax for type integer: "…"`, SQL Server's `Conversion failed when converting the nvarchar value '…'`, Blob Storage's `Invalid isoformat string: '…'` and Cosmos DB's `invalid literal for int()`. A watermark is a row's value, and the error was the alert's headline. Each was also FAILED and retried for ever, though no retry changes it. Each now stops as a configuration error naming the value's kind, as the Delta read already did. SQL Server checks the watermark once before reading (`TRY_CAST` to the column's type), since it binds it in four places; PostgreSQL catches the error only at the named cursor's `DECLARE`, where a bound value fails before any row.
  - **A Delta key change left the old key at the destination for good.** The change read dropped every update preimage, and an update that changes a key has its new key only in the postimage. A preimage whose key no postimage of its commit version holds is now a delete of that key, applied before the version's upserts. No pairing is needed: the key is unique at the source, so no other row of that version held it.
  - **PostgreSQL CDC and SQL Server change tracking** passed the change-read case as written, key change included.
- **Local runs of PostgreSQL CDC:** the wal2json image installs its plugin from `apt.postgresql.org`, which some sandboxes can't reach. Ubuntu's `postgresql-16-wal2json` is 2.5, without `numeric-data-types-as-string`, which the engine uses: wal2json 2.6 built against the 16.15 server headers works in its place, and CI builds the image as written.
- **Not yet:** names that need quoting, `cancel`, and a source's own types beyond the common kinds. The existing per-connector tests stay where they are: a case moves here only when it holds for every source.
- **Run time:** about 15 seconds for its 36 cases, measured locally; in the `engine` job the 7 SQL Server cases skip, and the `azure-sql` job runs them.

## The rest of #434: quoting, types, name lengths, cancel and read errors (2026-11-20)

- **Why:** the first passes of both contracts left these out (each record's "Not yet"); they were added before #434's pull request, on the maintainer's order, so it closes the issue.
- **Added to the source contract:**
  - names that need quoting: a table and columns, the cursor among them, named with a space, a dot, both quotes and a bracket, read whole and incrementally;
  - the typed case widened to each source's other kinds: uuid, binary, arrays, times, an interval, a naive timestamp, smallint, bigint, real, money, a Delta list and struct (read as jsonb), a Cosmos DB array and a property that is null;
  - a row the source's own read fails on: a view whose cast fails on PostgreSQL and SQL Server, and a row outside the sample that typed its column for a folder (JSON Lines; CSV's columns are text, which any value fits) and for Cosmos DB;
  - cancel from another thread, while the read waits in the source's own I/O (another session's lock on PostgreSQL and SQL Server, a GET or a page held back by the fakes): the read fails rather than finishing.
- **Added to the destination contract:**
  - a table and a column named at the limit pre-flight enforces, in characters wider than one unit (`é` on PostgreSQL's 63 bytes, an emoji on SQL Server's 128 UTF-16 units), written and found whole on a second run;
  - cancel while a merge waits on another session's lock on the final table: the merge fails and the table is as it was;
  - a value that doesn't fit stays out of the whole stored traceback, not only its headline.
- **What it found:**
  - **PostgreSQL and SQL Server named a row's value** when the source's own query failed on it (`invalid input syntax for type integer: "…"`, `Conversion failed when converting the nvarchar value '…'`), as the alert's headline, and retried for ever. Each is now a configuration error naming the stream and the condition (PostgreSQL's SQLSTATE name) or SQL Server's error number.
  - **SQL Server's destination chained the driver's message** into four configuration errors, so the stored traceback, shown on the run's page, held the value that didn't convert or the duplicate key; the first pass had noted this and left it. They are raised `from None` now, as PostgreSQL's are.
  - **Nothing else:** every source read the quoted names; every value came typed as its canonical type says (PostgreSQL's `bytea` comes as a `memoryview`, which all three writers take); every destination kept names at its limit whole; cancel stopped every read and write it can stop.
- **Where they differ, on purpose (`OUTCOMES`):** Delta can't be interrupted: its read checks cancel only before each batch delta-rs hands over, and its write before each staged batch, so a merge under way finishes. A Blob Storage file already fetched is read to its end after a cancel; the executor's own check between records stops the run there. Delta has no `max_name_*`: its table name is its folder, ASCII up to 1,024 characters.
- **How each cancel case was checked:** with the `cancel()` call taken out, each stalled case fails (the read or merge finishes when the lock is released), so the cases measure the cancel, not the stall.
- **Run time:** in a local run of the whole suite (`--durations=0`, its containers already started by earlier tests), the source contract's 51 cases took about 11 seconds and the destination contract's 109 about 14; the whole suite, 4,104 tests, 8 minutes.


## The runs spec's lost click was a panel scrolled while it opened (2026-11-21)

#448: `e2e/runs.spec.ts` timed out waiting for the Cancel run dialog, once on #446 and once on #453, and passed when re-run.

- **Found in the trace** of the #453 failure: the click on **Cancel run** was reported done, and no dialog ever rendered. At the click the opening row's `.row-detail` had a scroll offset of 102px, and 71px a frame later.
- **Why.** An opened row grows over `--dur-enter` (180ms) inside `.row-detail`, which was `overflow: hidden`. The spec clicks **Cancel run**, the panel's last control, as soon as it exists, about 70ms in, while it is still cut off. `hidden` still lets a script scroll the box, so Playwright's scroll-into-view scrolled the panel to show the button; as the row went on growing, the browser took that offset back about 16px a frame, sliding the content under the pointer. With a frame between the press and the release, they landed on different elements, the click went to their common ancestor, and the button never got it. No frame in between, and it worked: hence once in a while.
- **Reproduced** here against the built SPA with the API mocked: with 30ms between press and release, the dialog was missing 12 times of 12 (press on **Copy run id**, release on the line above it). A plain `click()` didn't miss in 115 tries here, CPU throttled or not; the runner's timing is what it takes.
- **Fixed in the SPA, not the spec:** `.row-detail` is `overflow: clip`, which nothing can scroll. Playwright then waits until the button is really in view, and the content never moves. 60 clicks after it, throttled and not: the offset stays 0 and none missed. A keyboard user who tabbed to a control in a still-opening row had the same slide; a wait added to the spec would have left that.
- **Not checked here:** the spec itself against the stack, which this container can't build; CI's `e2e` job runs it.

## A feature shipped as 0.33.1, and 0.34.0 was cut by hand (2026-11-22)

- **What happened.** #471 (two fixes) merged at 15:52 UTC and release-please opened the release PR as 0.33.1. #472 (the limit on runs at once: features, and migration 0039 under a `BREAKING CHANGE` footer) merged at 16:39:00. The Release run for that push began rewriting the release PR as 0.34.0 and had changed its description, not yet its version commit, when the PR was merged at 16:39:31. That run failed; the next tagged `v0.33.1` on a master holding the feature, opened a 0.34.0 PR (#474) and closed it four seconds later, everything being released already.
- **What was published.** `v0.33.1` and its four images hold the feature and the migration; `0.33` and `latest` moved to them. `CHANGELOG.md` listed two fixes under 0.33.1 and the GitHub release's notes were headed 0.34.0. The scans passed, the web image's included.
- **Decided** (maintainer): the tag and images stay, since pulling a published tag confuses more than it mends. `CHANGELOG.md`'s 0.33.1 section now lists what the release holds, with a line saying so, and the next release is 0.34.0 by a `Release-As: 0.34.0` footer on an empty `chore` commit, release-please's own way to name a version. Not used here before: the release PR it opens is read before it is merged.
- **Also lost for a while:** three commits pushed to #472's branch after it had merged (a form fix and two changes to the race tests), and two status reports that named a review as pending on a pull request already merged. They are in the pull request that carries this section.
- **What it shows:** a release PR is safe to merge only once the Release run of the last merge to `master` has finished, and its title, description and version commit agree. Not yet a rule in `CLAUDE.md`.
- **Since** (the same day): `Release-As` did what it says, #476 came out as 0.34.0 in its title, description, `pyproject.toml` and `uv.lock`, and `v0.34.0` is tagged. The rule is now in `CLAUDE.md`, under Releases.

## 0.34.2 carries a migration: release-please left three commits out of its count (2026-11-22)

- **What happened:**
  - 21:59 UTC: #480 merged (a canceled run's hold on its place under a limit).
  - Its Release run finished and wrote the release PR, #482: 0.34.2, two bug fixes.
  - 22:17: #482 merged as it stood.
- **What #480 held:** five `fix` commits, two of them with a `BREAKING CHANGE` footer.
  - *Left out of the release PR* (made before 0.34.1 was released at 20:11):
    - `2e3b7bb8`, 19:25: the count of releasing runs, and migration 0040 (breaking);
    - `2e512701`, 19:33: the cancel and the expiry set the hold; the API reads the stale-claim threshold (breaking);
    - `12e896a9`, 20:00: the hold is its own claim's, and outlives a delete.
  - *Counted* (made after 20:11):
    - `971f4537`, 20:19: an execution runs only under its own claim;
    - `25aefcb2`, 20:37: only a delete waits for a hold, not a restart.
- **Why.** #480's branch was begun before 0.34.1 was released and merged after it. release-please left out the commits dated before that release. This is read from the dates above, not from release-please's source; `git log v0.34.1..master` lists all five.
- **Not caught.** The rule written that afternoon said to wait for the Release run and to see the PR name one version. Both were done. Nobody compared the PR's list with #480's commits, and the rule did not ask for it.
- **Decided** (maintainer): 0.34.2 stands, and its records are corrected after the fact, as 0.33.1's were.
  - `CHANGELOG.md`'s section lists all five fixes and both breaking changes, and opens by saying to treat it as a breaking upgrade, with what to run before starting it and before going back.
  - The GitHub release's notes follow once it is published.
  - Not re-cut as 0.35.0: that needed the merged release PR relabeled before anything tagged it, and its version commits reverted, neither done here before.
- **Publishing was held up separately.** The Release run for #482's merge did not start: GitHub refused every job of the account for a failed payment or a spending limit. No tag, release or image for 0.34.2 existed when this was written.
- **To do before every release PR is merged** (now in `CLAUDE.md`, Releases):
  - compare the PR with `git log <last tag>..master` (whole messages: a `BREAKING CHANGE` footer is in a commit's body, which `--oneline` hides): every `feat`, `fix` and `perf` is an entry, every `BREAKING CHANGE` is under its breaking changes, and the version is the one they call for;
  - rebase a branch begun before a release onto `master` before merging it;
  - if one is already merged, name the version with `Release-As`, which sets the number and nothing else, and write the left-out entries and breaking changes by hand, before merging the release PR, into both `CHANGELOG.md` on its branch and its description, which the GitHub release's notes are made from; last of all, since release-please rewrites both on the next merge to `master`. Not yet done here: 0.34.2's were corrected after it was merged.
- **Since:** Actions ran again once the organization's billing was put right; `v0.34.2` was tagged and its four images published and scanned by 23:32 UTC (the tag at 23:15), and the release's notes were then replaced with the corrected section.

## Snowflake's tests left CI for a workflow run by hand (2026-11-26)

- **Why:** the `snowflake` job ran against the maintainer's free account, whose credits were about to run out, with no money for more. Asked whether the job had to stay.
- **Measured:**
  - CI ran 100 times from 2026-11-23 to 2026-11-26, 25 of them pushes to `master`; the job ran on each that touched `engine/` or the shared files.
  - One run (45773794550) held the warehouse for 13 minutes 42 seconds of tests.
  - The warehouse's size and the account's balance were not read: a credit figure would be a guess.
- **What doing nothing meant:** the job set `FERRYMAN_REQUIRE_SNOWFLAKE`, so an account that doesn't answer fails it. With the credits gone, every pull request touching `engine/` and every push to `master` would fail, and the release workflow publishes nothing from a commit whose CI failed.
- **Decided** (maintainer): the job leaves `ci.yml` and the ruleset's required checks. `.github/workflows/snowflake.yml` runs the same two suites by hand (`workflow_dispatch`), still failing on a missing secret or account.
- **What still runs in CI:** the tests in `test_snowflake_destination.py` that need no account (28 of its 50 functions: the type mapping, staged values, key parsing, names, the endpoint check). The `engine` job has the driver from the dev dependencies and no account, so the other 22 and the contract's Snowflake cases skip there.
- **What is lost:** nothing checks the SQL Snowflake runs (`PUT` and `COPY`, the merge, deletes, schema changes, conversions, cancel) unless someone starts the workflow. There is no emulator in the repository, and none was tried. The Snowflake part of #481 waits for an account as before.
- **Rejected:** running the job only when Snowflake's files change. Fewer runs, but it still fails once the credits are gone.
- **The rule** (`CLAUDE.md`): run the workflow before merging a change to the Snowflake destination or to what every destination shares, and say so in the pull request when no account can be had.

## The release builds each image for arm64 too, under emulation (2026-11-26)

- **Asked for** by the maintainer (#306). The record of 2026-11-14 left arm64 until an image had been built and started on arm64. Since then the worker image was built on an arm64 Mac and ran about 790,000 rounds of SQL Server statements through `msodbcsql18` there (`engine-execution.md`, 2026-11-21). That is a build and the driver working, not the SQL Server suites.
- **Now** the release's `images` job sets `platforms: linux/amd64,linux/arm64` and installs QEMU for arm64 (`docker/setup-qemu-action`). Each tag is one manifest list, so `promote`'s `imagetools create` and the notes' digest (the list's) need no change.
- **The web image's `build` stage is `--platform=$BUILDPLATFORM`:** `dist/` is the same files for every platform, so only the nginx stage is emulated.
- **Cache:** the release reads CI's scope (amd64, this commit) and its own (`<image>-release`, both platforms, from the last release), and writes only its own. Writing CI's scope, as before, would have had CI's next run replace both platforms' layers with amd64 alone. An arm64 engine layer is therefore reused only when a release follows another within GitHub's seven days and nothing above it changed.
- **Checked here** (a cloud session, no Docker): every pinned `FROM` digest and the uv image's is a manifest list holding `linux/arm64` (read from the registries); Microsoft's Debian 12 repository serves an arm64 package index; the action's SHA is its `v4.4.0` tag (`git ls-remote`).
- **Not checked:** the emulated build itself, how long it takes (the job's limit went from 30 to 60 minutes on a guess), the API, scheduler and web images on arm64, nginx.org's arm64 packages for the web image's `apk upgrade`, and whether Dependabot still moves a `FROM --platform=…` line's digest. The first real build is the next release's, after its tag is made: if it fails, the release has no images until the workflow is run again by hand with its tag.
- **Not chosen:** building arm64 in CI on every pull request (three emulated engine builds a run); a native arm64 runner with per-platform pushes merged by digest, which is faster and more workflow, and whose availability on this plan was not checked.
- **Not scanned:** `scan` pulls on an amd64 runner, so it reads the amd64 half only. The arm64 half holds the same packages at the same versions unless a repository differs by architecture.

## The files and settings a public repository needs (2026-11-27)

- **From #304's remaining items,** before the repository is made public: `SECURITY.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, two issue forms with their `config.yml`, a pull request template and `CODEOWNERS`.
- **`SECURITY.md`** sends reports to GitHub's private vulnerability reporting, which exists only once the repository is public and the owner has switched it on. No email address is given: none exists for the project. Only the newest release gets fixes, since a fix ships as a release. It promises no reply time, the maintainer's choice in review: the draft said seven days, and one person can't hold to a number.
- **`CODE_OF_CONDUCT.md`** is our own short text adapted from the Contributor Covenant 2.1, not a copy of it. Its private channel is the same report form, with "Conduct" in the title, for want of an address. Replace it with an email address when the project has one.
- **`CONTRIBUTING.md` took the README's test instructions,** so they are written once; the README keeps a paragraph that links to it. It restates the commit, title and merge rules of `CLAUDE.md` for someone outside, which makes it a file to change with them (`CLAUDE.md`, "Contributor files"). Its contribution terms are in `product.md`.
- **The pull request template** is the checklist #304 asked for. Its first lines are comments, so a pull request opened without reading it shows nothing odd.
- **The issue forms** label `bug` and `enhancement`, which exist. Blank issues stay allowed: the maintainer's own (reviews, tasks, decisions) fit neither form.
- **`CODEOWNERS` is one line,** the maintainer for everything, which #304 made conditional on a second reviewer. It is added anyway because a public repository gets pull requests from other people, and the line requests the maintainer's review on each. The ruleset's `require_code_owner_review` stays false: the maintainer can't approve their own.
- **The workflows were read for what a fork's pull request can reach.** Only `ci.yml` runs on `pull_request` (never `pull_request_target`), with `contents: read` and no secret. `release.yml` runs on a push to `master` or by hand, `snowflake.yml` and `docs.yml` by hand or when called, `audit.yml` on a schedule or by hand; a fork's pull request starts none of them. The `azure-sql` job mounts the runner's Docker socket into a container running the pull request's code, which is acceptable on GitHub's hosted runners (one job, then discarded) and would not be on a self-hosted one.
- **The history was searched for secrets** before publication, all 1,897 commits on every branch and tag: by file name (`.env`, keys, certificates, dumps, `.mcp.json`) and by content (AWS, GitHub, Slack and Google key shapes, private key blocks, JWTs, Azure account keys and SAS signatures, and quoted values assigned to a password, secret, token or key). Every match is a documented example (`AKIAIOSFODNN7EXAMPLE`), a test fixture or a development default the engine refuses elsewhere (`operations.md`, 2026-11-25). Commit authors use GitHub's no-reply addresses. Two real addresses appear, both in third-party files: swagger-ui's license text and a Delta table fixture's commit log. gitleaks could not be run in the session that did this, so the search was `git log -G` over hand-written patterns: weaker than a scanner's rule set. GitHub's own secret scanning, switched on with the settings below, is the second pass.
- **What going public shows that the files don't:** every issue, pull request, review and comment, every workflow run's log, and the commit messages' links to private Claude sessions (which open for nobody else).
- **For the owner, in the repository's settings,** none of which a file here can set: private vulnerability reporting; secret scanning and push protection; Dependabot alerts and security updates; code scanning's default setup (free once public, the "Not done" of 2026-11-14); approval before workflows run for outside contributors; the workflow token's default left read-only and Actions not allowed to approve pull requests; the ruleset in `.github/rulesets/`; the four packages on ghcr.io made public, which the repository's visibility does not do.
- **Not checked:** the forms and the template render only on GitHub, on the default branch, so they are first seen after the merge.

## The demo database starts after Ferryman's own (2026-11-28)

- **Seen once,** on the release pull request 547: 13 e2e specs failed, each refused by `pg_server.check_server`, which took `demo-db` for the control plane's server. A rerun passed.
- **The likely cause, not proven:** Postgres makes a cluster's `system_identifier` at `initdb` from the time and the process id. `db` and `demo-db` start together from one image on a fresh runner, so both can be initialized in the same instant with the same pid and get one identifier. It was not reproduced.
- **Changed:** `demo-db` waits for `db` to be healthy (`docker-compose.yml`), so the two are never initialized together. The release compose file has no `demo-db`.
- **Not changed:** `check_server` still treats an equal identifier as the same server. That rule is what catches a replica or a restored copy of the control plane (#336).

## The MinIO fixture sends its own setup calls again (2026-11-30)

- **Asked for:** a fix for the e2e refusal above ("control-plane database server"). It was already made on 2026-11-28, and none of the 60 CI runs since shows it again. Nothing more was changed for it.
- **What did cost reruns since:** the `engine` job failed twice on `master` (2026-11-29, runs 46262912724 and 46314919166), both times with one error at the setup of `test_a_delta_table_in_a_folder_with_reserved_characters_is_the_one_read`: MinIO closed the connection on the `bucket` fixture's `create_bucket`, the first request after the test before it read a Delta table through delta-rs.
- **The cause is not known.** It was not reproduced. Both failures are the same request at the same place, which points at MinIO after delta-rs's connections close rather than at chance.
- **Changed:** the `bucket` fixture's botocore client makes up to three attempts (`minio.client(attempts=3)`). That client only arranges a test (make a bucket, put a file, read one back); the connector's requests go through its own pool and are sent once, so nothing the tests assert about the connector is retried. The readiness probe keeps one attempt.
- **From Copilot's review of #565:** botocore's `max_attempts` counts retries, so `attempts=3` was four requests and the probe's "one attempt" two. The fixture now sets `total_max_attempts`, which counts requests.
- **Seen once while checking that,** and not again in 14 runs: one test of `test_s3_minio.py` failed on the first run after the Docker daemon was restarted. Its output was not kept, so which test and why are not known.

## A benchmark anyone can run, which checks what it loaded (2026-12-05)

- **Asked for:** published numbers for how fast Ferryman loads, which someone else can reproduce. Until now every figure was a throwaway test in a session (`engine-data.md`, 2026-12-04), on a table of ten easy columns, and none of them checked what landed.
- **Built:** `engine/scripts/benchmark.py` and the guide's Benchmark page, which holds its results, the machine and how to run it.
- **It runs `RunExecutor` with the registered connectors, not a stack.** A compose stack would add the queue's wait (the worker's poll, up to five seconds) to every run and need images built first, and would measure the same read, stage and merge. The run records go to a SQLite file. The page says what that leaves out.
- **The table is made in Python from each row's id,** never by SQL on the source, so PostgreSQL, SQL Server and MySQL hold the same rows (one fingerprint, pinned for the first thousand rows by `test_benchmark.py`) and results from different sources and machines compare. It is made in a process of its own, so the memory a run is said to take is not the generator's.
- **The check reads with the drivers, never the connectors,** and compares by value in Python. A check that read through Ferryman's own sources would agree with whatever they got wrong. Its tests change a destination table by hand (a `NULL` to an empty text, a float by one step, a row deleted) and require each to be found.
- **Five runs, two pipelines:** a full load into an empty table, the same again with nothing changed, an incremental pipeline's first run, its run after 2% of the rows changed, and the full load after that change. Deletes, CDC and change tracking are not measured.
- **Measured (2026-12-05, cloud session, 4 cores, both servers in containers on the same machine):** full loads at 10,000,000 rows ran at about 90,000 rows a second from PostgreSQL to PostgreSQL, 30,000 to 36,000 from PostgreSQL to SQL Server and 39,000 to 42,000 from SQL Server to PostgreSQL, the same rates as at 1,000,000, with the worker's memory flat (372, 276 and 136 MB). MySQL as a source read 1,000,000 rows at 22,000 to 30,000 a second. In all nine benchmarks both destination tables matched the source. The page has every figure. One thing stood out and was not looked into: merging 200,000 changed rows into a 10,000,000-row SQL Server table took 25 s of that run's 31 s.
- **Not built:** a CI job. A shared runner's timings vary too much to publish, and a run takes minutes to an hour. The script's tests (300 rows, PostgreSQL to PostgreSQL) run in the `engine` job.
- **Never run:** servers on other machines, MariaDB, more than 10,000,000 rows, a Snowflake or Delta destination (the script has neither).
- **From Copilot's review of #610:** the script dropped its PostgreSQL schema with `CASCADE` and its MySQL database whole, which on a server of someone's own could take a view or a foreign key of theirs with it. It now drops only its three tables, with no `CASCADE`, on every database. Its own MySQL connections follow the connection's `sslmode`, and its MySQL table is `utf8mb4` whatever the server's default.
- **From its second review:** a run's housekeeping drops staging tables that no pipeline of its control plane owns, and the benchmark's control plane knows only its own two pipelines, so a `_dr_staging_*` table of another deployment in `ferryman_bench_dst` would have been dropped. The script now stops before any run when either namespace holds a table that is not its own. Peak memory was 1,024 times too high on macOS, where `ru_maxrss` is bytes; not run on a Mac.
- **From its third review:** SQL Server and MySQL drop a table a view reads (PostgreSQL refuses), so "no `CASCADE`" keeps a view of someone's only on PostgreSQL. Not guarded: the tables are the benchmark's own, in namespaces named for it, and it makes the source table again at once, when such a view reads again. What was real: the source table was dropped before the destination namespace was checked, so a refusal left the source without it. Both namespaces are now checked before either is touched.

## Dependabot's weekly updates come as one pull request (2026-12-06)

- **Asked for:** the week's four Dependabot pull requests (#612 to #615: the test Postgres image, two actions, eight SPA packages, four engine packages) as one, and fewer of them from now on. Each pull request is a CI run and a Copilot review, and the owner pays for both.
- **This week's four** are Dependabot's own commits, picked onto one branch from `master` unchanged. None touched a file another did, so no lock was resolved by hand; `uv lock --check` and `npm ci` agree with the locks as picked.
- **From now on** `.github/dependabot.yml` puts all five entries in one multi-ecosystem group (`multi-ecosystem-groups`, `dependencies`), which Dependabot opens as one pull request across ecosystems. The schedule and the `chore` prefix moved to the group, where GitHub's documentation says they belong (a `commit-message` on an entry of such a group is a configuration error); each entry keeps its `ignore` list and names `patterns: ["*"]`, which such a group requires.
- **What this gives up:** the 2026-11-14 rule that a major version comes alone. The documentation shows no `update-types` for a multi-ecosystem group, so a major version is expected to arrive in the weekly pull request with the rest, and has to be noticed there. Its one commit also covers every ecosystem, where each had its own.
- **Not checked:** the file against GitHub's validator, which reads it only on the default branch (the repository's Dependency graph page, Dependabot tab, after merge). From the documentation and not from a run: that an entry's `ignore` and the docker entry's `directories` behave inside a multi-ecosystem group as they did outside one, and that an entry needs no `schedule` of its own (the documentation's examples have none). The first weekly pull request after merge is the check: if it moves uv's image, a line the project chose, SQLAlchemy or FastAPI, the `ignore` lists are not being read and the per-ecosystem groups go back.

## Three failures outside the code are waited out (2026-12-09)

- **Asked for** (maintainer): retries for the three things that kept failing CI and the release with nothing wrong in the commit. Each failure costs a rerun by hand, and a release publishes nothing until its commit's CI is green.
- **This is not the e2e rule.** "No retries. A flake is a cause" stands for the specs and for what the tests assert. Nothing here sends a connector's request, or an assertion, a second time: all three are the test's or the workflow's own arranging.
- **MinIO's `create_bucket`.** The 2026-11-30 change (three attempts by botocore) was not the fix: the same test, `test_a_delta_table_in_a_folder_with_reserved_characters_is_the_one_read`, failed at the same request four more times (#576, #605, #618, #633), each after `attempt=3; max=3`. botocore's three attempts come within about three seconds. The fixture now also waits 1, 2, 4, 8 and 15 seconds between further tries (`_make_bucket`), and takes "already owned by you" as made.
- **The cause is still not known,** and the wait is a guess that MinIO needs longer than three seconds. Tried on 2026-12-09: the two Delta tests 12 times and the whole file 60 times, each on a fresh MinIO, all passed, so it likely needs the full suite's load or what runs before it. When the half minute isn't enough either, the failure now prints MinIO's last log lines (`minio.logs()`), which no failure so far has shown. If it fails again with them, read them before changing the wait.
- **A test image's pull.** On the 0.65.0 release commit one failed pull of Azurite's image errored all 125 of its tests, and the log showed only `No such image`: docker-py reads a pull's answer without looking at it, so a pull that broke off shows as the image missing when the container is made. Every fixture now starts its container through `tests.conftest.started`, which starts it again after 5 and then 20 seconds when the image is missing or the registry refused the pull, and at once fails on anything else (no daemon, a container that didn't come up), so a machine without Docker waits no longer than before. Seen while writing it: Docker Hub answering 429 to a pull, which reaches the fixture as the pull's own error and is why that is covered too.
- **GHCR's push.** The same release's `images` job failed for two of the four images with `blob unknown to registry` while the other two pushed. Why is not known; the four push at once and the engine's three share layers, which is a guess. The push step may now fail once: a minute later a second step pushes again from the layers the first built. Its inputs are a copy of the first's, since a step can't be run twice.
- **From Copilot's review of #634:** the second push step first left out `no-cache-filters`, to push what was built instead of building the last stage again. But the first step can fail in its build as well as its push, and the second would then have taken the last release's upgraded packages from the cache, publishing an image without the day's fixes. It keeps the filter. And "already owned by you" was taken as made only on the fixture's own later tries, though botocore's second request inside the first try gets the same answer; the bucket's name is new each time, so that answer always means this call made it.
- **Rejected:** pushing the four images one after another, which would test the guess but makes every release slower for a failure seen once; a third-party retry action, which wraps `run:` commands, not an action.
- **Never run:** the second push step (it runs only after a failed push), `started`'s second pull against a registry that really failed (its tests use a stand-in container), and the MinIO wait against the failure itself, which has not been reproduced. The first release that hits one of them is the first run.

## The first grouped Dependabot pull request: TypeScript 7 held back, cryptography 51 taken (2026-12-13)

- **What came:** #647, the first weekly pull request from the one group: six SPA packages, six engine packages, the Node image's digest and one action. The ignore lists held inside a multi-ecosystem group, which was unverified on 2026-12-06: SQLAlchemy moved only its patch (2.0.58 to 2.0.59), and FastAPI and uv's image did not move.
- **It failed four jobs, from three causes.** It is replaced by a pull request with Dependabot's commit unchanged and one commit for each fix.
- **TypeScript 6.0.3 to 7.0.2** failed `npm ci`, and with it `web`, `e2e` and `chart` (the web image's build): typescript-eslint 8.75.0 declares `peer typescript@">=4.8.4 <6.1.0"`, and npm refuses the tree. TypeScript goes back to `~6.0.2` with the lock resolved again, and `.github/dependabot.yml` ignores its major: it moves by hand once typescript-eslint takes it. Rejected: `--legacy-peer-deps`, which would run a linter on a compiler it says it does not support. Whether the SPA builds on TypeScript 7 was not tried.
- **The fonts' patch (`@fontsource/inter` and `geist-mono` 5.3.0 to 5.3.1)** failed `test_the_fonts_are_the_spa_s_versions`: the API's docs pages vendor the same fonts at the version in `docs_assets/manifest.json`. The five files in 5.3.1 are byte for byte the ones vendored, so only the manifest's two versions moved. Every font bump from Dependabot will fail this test until someone moves the manifest: that is the test working, since Dependabot can't copy the files.
- **cryptography 50.0.2 to 51.0.1** failed two tests and no product code. Its `Fernet` and `MultiFernet` are now Rust types: `MultiFernet` can't be subclassed, so the rotation test's stand-in wraps one instead; and a key written with `+/` for `-_` is no longer a key (one with spaces or a newline in it still is, seen by trying both on 51.0.1). `Settings` still compares a published key by its bytes under the looser reading, which refuses every spelling either version takes, and the test now states that the spellings are the same bytes with `base64` rather than through Fernet's private `_signing_key`, which is gone. `pyproject.toml` still allows cryptography 48, so the looser comparison stays.
- **Checked here:** the SPA's lint, format check, tests and build on the resolved lock; ruff, mypy and the four affected engine test files on cryptography 51.0.1. The whole engine suite, `e2e` and `chart` run in CI.

## The benchmark reads files, writes Delta tables and follows changes (2026-12-13)

- **Why:** the published benchmark timed only PostgreSQL, SQL Server and MySQL into PostgreSQL and SQL Server, by full and incremental reads. The 2026-12-12 assessment found the page silent on the rest of what the product is now aimed at (`product.md`, 2026-12-12): files, Delta tables and change reads. The maintainer accepted widening it before the next performance work, which it is meant to measure.
- **Built:** `--source parquet` (a folder of Parquet files of 100,000 rows in Blob Storage), `--destination delta` (a Delta table there), and two more runs from a source the script can follow by its changes (`CHANGE_READS`: SQL Server's change tracking, MySQL's binary log): a first change read, taken before the source's rows change, and one after. Its third table is compared with the source as the other two are.
- **Storage is Azurite in the script's own container,** reached as the connector tests reach it, by patching the endpoint check and the client's pool: the connectors have no setting that names another host, on purpose. With settings of the user's own it uses the real account and patches nothing. A container has no namespaces, so the rule "only in a namespace of its own" became "only in a container of its own": it stops when the container holds a file outside its four folders.
- **A folder's files are never rewritten,** so its change is 1% of new rows in a new file, where a database's is 1% updated and 1% added. The page says so beside the table.
- **Left out:** PostgreSQL's CDC (it needs a server image with wal2json, which the script's stock `postgres:16-alpine` lacks), a Delta table's change feed as a source, CSV and JSON files (still by records), S3, Cosmos DB and Snowflake.
- **Measured (2026-12-13, commit `5d969d4`, cloud session, 4 cores, everything on one machine):** all twelve pairs at 1,000,000 rows, every table matching the source. Full loads ran at 78,000 to 89,000 rows a second from PostgreSQL to PostgreSQL, 103,000 to 139,000 into a Delta table from PostgreSQL or Parquet files, 46,000 to 68,000 from SQL Server or MySQL into PostgreSQL or a Delta table, and 23,000 to 40,000 into SQL Server from anything. The page has every figure. The first PostgreSQL to PostgreSQL benchmark of the session took 16.1 s for its first load (merge 7.8 s) and 11.3 s (merge 3.0 s) when run again after the other eleven; the page has the second, and both files are kept.
- **Seen, not fixed here:**
  - A change read's first run, which reads the whole table, took 29 to 53 s where a full load of the same table took 17 to 30 s. Its rows go by records (`executor._by_batches` refuses a change read), and into PostgreSQL its merge took 17 to 19 s against 3 s: `apply_changes` has no plain insert into an empty table as `merge_to_final` has.
  - Writing a Delta table peaked at 1.6 to 1.8 GB for 1,000,000 rows, against 0.2 to 0.4 GB for the other destinations. Not measured at 10,000,000.
  - Into SQL Server the merge is a third to a half of every full load (9 to 23 s).
- **Review of #652 (Copilot):** the emulator's patches were global, so a benchmark with a real storage account on one side and the script's emulator on the other sent the real account's requests to Azurite. Each patch now answers only for the emulator's account and hands any other to the original. A second review found the Parquet files left the types of their text, float and flag columns to pyarrow, so a file whose rows all lacked a discount (the one new row of a two-row benchmark) said the column had no type and the incremental run stopped; every column's type is now declared, the same types as before.
- **Change reads measured again the same day** (`5bf5092`), after a change read's first run was given a plain insert on PostgreSQL and its snapshot by batches (`engine-data.md`, 2026-12-13): 19 to 41 s, every table matching. The page's change-read table holds those; its table of full and incremental loads is still the first measurement, and the full loads timed beside the new change reads ran 1 to 12 s slower than there, which is how much one session's runs differ from another's.
- **Not run:** 10,000,000 rows for the new pairs, a real storage account, servers on other machines.

## jsdom 31.1.0 answers matchMedia, and the tests take it away (2026-12-13)

- **What came:** #649, the second grouped Dependabot pull request: jsdom 31.0.0 to 31.1.0, `@types/node`, hypothesis and the release-please action. It failed `web` with nine tests in three files (`theme.test.ts`, `Layout.test.tsx`, `Pipelines.test.tsx`), reproduced here on the same lock.
- **The cause:** jsdom had no `window.matchMedia`, and the tests were written on that: a test that needs a query to match stubs `matchMedia` and names the query, and every other test is a browser that can't be asked (the dark theme, the open sidebar, every column's heading). 31.1.0 implements it, and answers as a 1024px window on a light system: `(prefers-color-scheme: light)` matches, the rail's query matches, and the `wide-col` headings count as hidden.
- **The fix** is one line in `src/test/setup.ts`, which removes `matchMedia` before any test runs. `vi.unstubAllGlobals` then puts back its absence, as before. No product code changed: the `typeof window.matchMedia !== 'function'` guards are what the "can't be asked" tests cover.
- **Rejected:** stubbing a `matchMedia` that matches nothing in each of the nine tests, which leaves every later test to find the same surprise; and taking jsdom's answers as the default, which would make the rail and the light theme what an unstubbed test renders, with no layout behind either.
- **Checked here:** the SPA's lint, format check, whole test run and build on the pull request's lock. The engine's part (hypothesis) passed in #649's own CI run.

## The guide's prose rewritten, and a rule for it (2026-12-13)

- **Asked for:** the owner read the guide and found it mechanical: wording clumped, sentences that seemed to run.
- **Measured first, which changed the diagnosis.** Sentences were short (a median of 10 to 16 words on every page, at most 8% over 30). The trouble was the phrasing and the packing: noun phrases built from relative clauses ("every pipeline the change moves", "by how they stand now"), facts set side by side with no "because" or "if", pronouns reaching back three sentences, colons for connectives, and long blocks. `using.md` had 9 paragraphs over 100 words (one of 227) and 32 bullets over 60; `connectors.md` 25 such bullets and 7 table cells over 60 words; `operations.md` was one bulleted list with no heading.
- **Rewritten:** all thirteen pages of `docs/site/` but the changelog. A full pass on `using.md`, `connectors.md`, `operations.md`, `index.md`, `limits.md` and `files.md`; only the passages that broke the rule on the other seven. Facts were kept one for one, and every heading that existed keeps its text, so no link changed. Headings and tables were added: `operations.md` has 18 headings, `using.md` 54 where it had 19.
- **After:** no paragraph over 100 words on any page (the longest is 85), bullets over 60 words down from 88 to 21, table cells over 60 words from 18 to 6.
- **Checked:** a script compared each page's headings, links, code literals, numbers, code blocks and figures with the page before; `npm run build` in `docs/site` passes, anchors included. The facts were not audited against the code again, beyond the sentences whose meaning had to be settled there.
- **Not touched:** these decision records, which keep what was written, and `docs/superpowers/specs/`, dated designs nobody reads as a guide.
- **The rule** is one line under "The guide" in `CLAUDE.md`. The guide had none for its prose, and its voice had followed these records' compressed one.

## The SQL Server access checks run in CI (2026-12-28)

`tests/connectors/test_access_checks_sqlserver.py` was in no job: the `engine` job skips it for want of the driver, and `azure-sql` didn't name it. It is in that job's list, and in the command in `engine/CLAUDE.md`.
