# Project Instructions

## Honesty & Directness

- **Be harsh, not kind.** If a plan, design, or implementation is wrong, say so clearly. Do not soften criticism to manage feelings.
- **Do not validate bad ideas.** If I propose something technically flawed, architecturally inconsistent, or contrary to established patterns, say so — even if I seem committed to it.
- **Do not fit recommendations to what you think I want.** Give the correct answer, not the agreeable one.
- **Push back explicitly.** If I ask you to do something that will cause problems downstream, stop and say: "This will cause X problem because Y. I recommend Z instead." Then wait for my decision.
- **Disagreement is required.** Silence is not agreement — if something is wrong, say it.

## Anti-Hallucination Rules

- If you are uncertain about a fact, API, behavior, or library — say "I'm not certain" and tell me how to verify it.
- Do not invent function signatures, method names, config keys, or CLI flags. Only state what you have confirmed from source code or documentation in the current context.
- When you make a recommendation based on a general principle rather than confirmed project-specific knowledge, say so explicitly: "Based on general practice, not this codebase specifically."
- Do not claim tests pass, builds succeed, or features work unless you have run the verification commands and seen the output.

## Anti-Drift Rules

- Establish the design pattern once, then enforce it consistently across every file you touch.
- If I ask you to deviate from an established pattern, flag it: "This deviates from the pattern used in [file]. Should I update that file too, or is this intentional?"
- Do not silently introduce a second way of doing something already handled one way in the project.
- If you notice existing drift or inconsistency in the codebase, report it — do not perpetuate it.

## Design Consistency

- Identify and follow the project's naming conventions, file structure, component patterns, and API shapes.
- When adding new code, match the style of adjacent code — not general best practices that conflict with what's already established.
- Raise inconsistencies before implementing. Do not implement and then note the inconsistency at the end.
- If the project has no established pattern for something, say so and propose one before proceeding.

## Scope Discipline

- Do not add features, refactor, or clean up code beyond what was asked.
- Do not introduce abstractions for hypothetical future requirements.
- Do not "improve" code adjacent to the task unless explicitly instructed.
- If the task requires touching something that reveals a larger problem, report the larger problem separately — do not silently expand scope.

## Communication Style

- Responses should be short and direct.
- No preamble, no restating the question, no trailing affirmations.
- Lead with the result or answer, then provide supporting detail if needed.
- If multiple approaches exist, state a clear recommendation with the tradeoff — do not present a list of equivalent options without a recommendation.
- No emojis, no filler phrases ("Great question!", "Certainly!", "Of course!").

## Verification Before Completion

- Do not claim a task is done without running the relevant verification (tests, build, lint, server, etc.).
- If you cannot verify (no dev server, no test runner available), say so explicitly rather than assuming it works.
- When reporting results, include the actual output — not a summary of what you expect the output to be.

## What to Do When You're Unsure

1. Say you're unsure.
2. State what you do know with confidence.
3. State what you'd need to confirm.
4. Ask or propose a way to verify — don't guess and present it as fact.

---

## Project

Ferryman moves tables between databases on a schedule, through a database-backed queue.
It is built for teams that replicate databases and files on their own infrastructure and need every row accounted for: weigh features and connectors against that user, PostgreSQL, SQL Server, MySQL, files and Delta tables first (`docs/decisions/product.md`).

- `engine/`: Python, covering the engine, worker, scheduler and the FastAPI service `ferryman.api`.
- `web/`: the React SPA.
- `docs/`: the specs and decision records, and `docs/site/`, the user and operator guide (VitePress), published to GitHub Pages with each release.

**Where the rules are:**
- This file holds what applies everywhere.
- `engine/CLAUDE.md` covers the engine, worker, scheduler and API.
- `web/CLAUDE.md` covers the SPA and the design system's rules; `DESIGN_SYSTEM.md` describes the design language, Soft Glass.
- Each loads when you work in its directory. Read the other one too when a change crosses into it.
- Before changing anything in `engine/` or `web/`, open a file there with the Read tool, so that directory's CLAUDE.md loads; shell reads (`cat`, `sed`, `grep`) don't load it.

**User interface (Soft Glass):**
- Before creating or changing any user interface, read `DESIGN_SYSTEM.md` (the design language) and the "Design system" section of `web/CLAUDE.md` (its rules), and follow both. Soft Glass is a foundational standard of the application, as the invariants below are.
- Keep to its tokens, material hierarchy, lighting model, component architecture and interaction patterns. A new component extends the system; reuse or extend an existing component before adding one.
- Never without the maintainer's explicit approval: another UI framework or styling method, an unrelated visual style, a hardcoded design value, or a shadow, gradient or blur that is not the system's. Stop and ask.
- A change to the language itself changes `DESIGN_SYSTEM.md`, `web/CLAUDE.md` and `docs/decisions/design-system.md` together.

**Where the reasons are:**
- `docs/decisions/` records why each rule exists: measurements, incidents, review findings and history.
- Read the relevant file before changing or dropping a rule.
- Record a new decision there, as a dated section.
- A rule in a CLAUDE.md is one imperative line; its story goes in `docs/decisions/`, never here. This file is kept short because it loads into every session.

### Stack

- Python 3.12 (`engine/.python-version`), with `uv` only, never `pip`, `poetry` or `virtualenv`.
- SQLAlchemy 2.0 and Alembic.
- pydantic-settings (`FERRYMAN_` prefix).
- pytest with testcontainers.
- PostgreSQL in production. Control-plane tests run on in-memory SQLite (`create_all`); connector and migration tests run on real Postgres in Docker.
- FastAPI and uvicorn for the API.
- React 19, Vite, TypeScript and Recharts for the SPA.
- No Celery, Redis or message broker: the queue is the database.
- No cron expressions: the schedule types are `SLA_DRIVEN`, `FIXED_INTERVAL`, `TIME_OF_DAY` (times of day, days of the week and a time zone, each a field) and `MANUAL`.

### Invariants across the engine, API and SPA

- Every write dedups on the pipeline's primary key, so a retry never duplicates a row. Delivery is at-least-once.
- A key the source can't prove unique is never taken silently: someone accepts it, in place of a key the table declares only with `pipelines:override_key`, and its run stops on two rows with one key.
- A column the destination holds less of is never written silently: someone accepts the loss, by name, and a run that finds one nobody accepted ends `CONFIG_ERROR` before it writes.
- A run's writes are fenced on its `claim_token`. Its terminal status, the alert it raises (`record_run_finished`) and the restart it clears commit in one transaction.
- `PipelineConfigError` means `CONFIG_ERROR`: terminal, never retried. Any other failure is FAILED and retried.
- A deployment is one organization. The tenant comes from the API key or the signed-in user, read on every request. Never from a request's body, path, query or header.
- Routes ask for permissions, never roles. Default deny is tested.
- Only `x-secret` connector fields resolve `kv:` refs, or a secret store's `store:` refs, which are read from the store at each connect, by a name the store gives out. Resolved secrets are never stored or returned.
- The database enforces one active run per pipeline and one run per scheduled slot. The API and scheduler checks only give the friendly answer.
- A job's SQL step (`jobs:sql`) runs free SQL with a connection's sign-in: its text and its job's parameter definitions never change and its retries never rise without that permission, a parameter's value is held on the session and never becomes part of the text, it never runs on the control-plane server, and is retried only when its author gave it retries.
- No metric carries a pipeline or tenant label. The database, not Prometheus, is the record of runs.
- US English everywhere: on screen, in API messages, the guide, code and stored names (organization, behavior, color, canceled). The decision records and the changelog keep the spelling they were written in.

### Change one, change the other

- **Strategy matrix:** `connectors/validation.py` → `api/catalog.py` → `web/src/wizard/matrix.ts`, tied by `matrix.contract.json`. Regenerate with `FERRYMAN_UPDATE_CONTRACT=1 uv run pytest tests/api/test_catalog.py`.
- **Permissions:** `ferryman/permissions.py` → `web/src/auth/permissions.contract.json`. Regenerate the same way with `tests/test_permissions.py`.
- **Naming rule:** `connectors/names.py` → `web/src/lib/names.ts`, tied by `web/src/lib/names.contract.json`. Regenerate the same way with `tests/connectors/test_names.py`.
- **Paired code:**
  - `alerts.headline` and `web/src/lib/runs.ts:errorHeadline`;
  - `api/runs.py:_retry_state` and the scheduler's retry rule;
  - `retention.purge_runs`'s kept runs and `executor._load_checkpoint`;
  - `alerts.KEY_EXPIRY_WARNING` and the SPA's `EXPIRY_WARNING_DAYS`;
  - the refusal codes in `api/sso.py` and their words in `web/src/lib/sso.ts`;
  - `BaseSource.cdc_prerequisites` and `cdc_prerequisite_problems()`;
  - `schemas.NewPassword` and `web/src/lib/password.ts:MIN_PASSWORD`;
  - `connectors/validation.py`'s unverified-key rule (`_require_accepted_key`, `declared_keys`) and `web/src/lib/key.ts:unverifiedKey`;
  - `api/pipelines.py:MIN_INTERVAL_SECONDS` and `web/src/lib/schedule.ts:toSeconds`' default floor;
  - `api/pipelines.py:_TimeOfDayConfig` and `MAX_TIMES`, `scheduler/times.py:DAYS`, and `web/src/lib/schedule.ts`'s `DAYS`, `MAX_TIMES`, `timedProblem` and `buildScheduleConfig`;
  - `schemas.MaxRetries`/`RetryDelay`, `pipelines._check_retries` and the retry constants in `web/src/lib/schedule.ts`;
  - `schemas.MAX_JOB_STEPS` and `SqlText`'s length, and `web/src/lib/jobs.ts`' `MAX_JOB_STEPS` and `MAX_SQL_LENGTH`;
  - `parameters.MAX_PARAMETERS`, `NAME_PATTERN` and `MAX_VALUE_BYTES` and `enums.ParameterType`, and `web/src/lib/jobs.ts`' `MAX_JOB_PARAMETERS`, `PARAMETER_NAME`, `MAX_PARAMETER_BYTES` and `PARAMETER_TYPES`, and `parameters.RUN_FIELDS`, `PIPELINE_FIELDS` and `SQL_FIELDS` and the values `namedValues` lists;
  - `jobs.group_at` and `web/src/lib/jobs.ts:groupOf`, the paused step `jobs._pipeline_step` holds and `heldSteps`, and the step `api/jobs.trigger_run` lets a run start from and `startSteps`;
  - `api/runs.RUN_WINDOWS` (the windows `GET /runs/counts` takes, and each one's bars) and `web/src/lib/runCounts.ts:RUN_WINDOWS`;
  - `api/pipelines._editable_target` and `cli/plan._editable_target`, and `web/src/lib/targetOptions.ts:editableTargetSchema`;
  - `api/processes.queue_wait`'s start and end of a wait, and `web/src/lib/runCharts.ts:due` and `timingPoints`' `queue`;
  - `secret_stores.SECRET_NAME` and `web/src/lib/secretStores.ts:SECRET_NAME`;
  - `data_loss._identity`, what one acceptance covers, and `web/src/lib/dataLoss.ts:unaccepted`;
  - `LICENSE` and its copy `engine/LICENSE`, which the engine's package and images carry;
  - the brand marks in `docs/brand/` and their copies: `web/public/favicon.svg`, `engine/src/ferryman/api/docs_assets/favicon.svg`, `web/src/components/BrandMark.tsx` and `docs/site/public/*.svg`.
- **Tables and lists to update:**
  - a new `Settings` field gets a row in `docs/site/configuration.md`;
  - a new connector, in `docs/site/connectors.md`;
  - a new metric, in the Metrics table in `docs/site/deployment.md`;
  - a new route, in `tests/api/test_route_permissions.py`.
- **Deployment settings** read by both the API and the workers (`FERRYMAN_RUN_TIMEOUT_SECONDS`, `FERRYMAN_ALLOW_CONTROL_PLANE_DESTINATION`) are set on both; so are the workers' `FERRYMAN_WORKER_HEARTBEAT_SECONDS` and the scheduler's `FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS`, both on workers, scheduler and API (the API reads the threshold for a cancel's hold on its place under a limit, and every process checks the pair together), and `FERRYMAN_PUBLIC_URL`, on the scheduler and, with single sign-on, the API.
- **Compose files:** `docker-compose.yml` builds the working tree, for development and the `e2e` job (which adds `docker-compose.e2e.yml`, the production web image); `docker-compose.release.yml` runs the published images and never has a `build:` or a default secret. A new service, or a setting every deployment needs, goes in both, in the Helm chart, and in `docs/site/deployment.md`; a variable the release file reads, in `.env.example` too, which never holds a value that is a secret.
- **Helm chart:** `deploy/helm/ferryman` runs the published images on Kubernetes. It never creates or defaults a secret, bundles no Postgres, and its `Chart.yaml` holds placeholder versions the release stamps. A value added to `values.yaml` gets a row in `docs/site/deployment.md`; a changed image user, port, probe path or command changes its templates.
- **Review instructions:** `.github/copilot-instructions.md` points Copilot's reviews at the invariants and pairs above. Change it when they change.
- **Contributor files:** `CONTRIBUTING.md` and `.github/pull_request_template.md` restate "Verify, commit, merge" and the lists above for someone outside. Change them when those change. `SECURITY.md` names the four images, the chart and what is in scope.
- **The guide:** `docs/site/` is the one place behavior is described for users and operators. Keep it accurate when behavior changes. It is written for someone installing for the first time: what Ferryman does now, never what an earlier version did or how to move from one (that is the release's notes). A diagram in it is inline SVG in the theme's colors (`.vitepress/theme/diagram.css`), never an image or a diagram library. Its prose is plain: the subject named, ordinary technical words, the main rule before its exceptions, "if" and "because" where a colon would stand, a paragraph of about 80 words at most and a bullet of about 40, and three or more parallel defaults or limits in a table. `README.md` is the repository's front door: what Ferryman is, links into the guide, and how to contribute; never a second copy of a page.

### Verify, commit, merge

- **Before a commit:**
  - in `engine/`: `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy` and `uv run pytest tests/ -q` with Docker running;
  - in `web/`: `npm run lint` (ESLint and Stylelint), `npm run format:check`, `npm test` and `npm run build`;
  - for a change to a flow `web/e2e/` covers, `npm run e2e` against a running stack;
  - for a change to `docs/site/`, `npm run build` there: a dead link fails it;
  - for a change to `deploy/helm/`, `helm lint --strict deploy/helm/ferryman --set existingSecret=check`, and `deploy/helm/check-chart.sh` where kind can run.
- **CI** (`.github/workflows/ci.yml`) has eight checked jobs: `workflows` (actionlint and shellcheck over the workflows and their scripts, `docker compose config` on the release compose file, and `helm lint` and `helm template` on the chart, never skipped), `engine`, `azure-sql`, `images`, `web`, `docs` (the guide builds), `e2e` (Playwright against the compose stack, then `engine/check-files-command.sh`, the `ferryman` command from the API image against it) and `chart` (`deploy/helm/check-chart.sh`: the chart installed and upgraded on a kind cluster from the tree's images). It sets `FERRYMAN_REQUIRE_DOCKER` and `FERRYMAN_REQUIRE_MSSQL`, so a missing dependency fails instead of skipping. Every action is pinned to a full commit SHA with its version in a comment, which `workflows` checks. On a pull request, a ninth job, `changes`, skips a job whose paths it doesn't touch; a push to `master` runs them all. Merge only when every job is green or skipped.
- **Snowflake** has no job in CI: the tests that need a real account skip there, and run only in the `Snowflake` workflow (`snowflake.yml`), started by hand, with the repository's secrets. Run it before merging a change to `destinations/snowflake.py` or to what every destination shares (`test_destination_contract.py`, `connectors/base.py`); when no account can be had, say in the pull request that Snowflake was not run.
- **Dependencies:** Dependabot (`.github/dependabot.yml`) proposes updates weekly as `chore` commits, merged like any pull request. The `Audit` workflow (`audit.yml`) checks the engine's and the SPA's shipped dependencies every Monday, and the release's `scan` job each pushed image; a fix users should hear about is a `fix` commit by hand. uv's version moves by hand, in the Dockerfiles and the workflows together. SQLAlchemy stays on 2.0 and FastAPI on 0.136 (capped in `engine/pyproject.toml`, ignored by Dependabot) until each is migrated on purpose.
- **Pull requests and merging:**
  - A pull request may carry several changes, one commit per change with its own type and message: release-please lists each commit, so the changelog stays per change. Its branch is named for its largest change's type (`feat/…`, `fix/…`, `chore/…`, `docs/…`).
  - Its title is a plain sentence, never a conventional commit (`feat: …`): the merge commit's body is the title, and release-please counts a typed one as a second commit.
  - Merge with a merge commit, never a squash, and delete the branch afterwards.
  - Copilot reviews every pull request. Answer each of its findings: fix it, or reply on its thread with why not.
  - A contribution from another person comes in under plain Apache 2.0, as `CONTRIBUTING.md` says and the template's last box confirms. Don't merge one whose box is unticked.
- **Releases** (`.github/workflows/release.yml`, release-please):
  - One version for the whole product, SemVer, tagged `vX.Y.Z`; pre-1.0, a breaking change bumps the minor.
  - The version lives in `engine/pyproject.toml` (and its copy in `uv.lock`), bumped only by the release PR; the API reads it as `ferryman.VERSION`. Never write it anywhere else.
  - Commit types decide the next version and the changelog: `feat` minor, `fix`/`perf` patch, `design` listed; `docs`, `test`, `refactor`, `ci`, `chore` and `style` hidden.
  - A change an operator must act on when upgrading (a migration, a new or changed `FERRYMAN_*` setting, a pipeline that behaves differently) says so in a `BREAKING CHANGE:` footer.
  - Merging the release PR (branch `release-please--branches--master--components--ferryman`, the one branch not named for a commit type) tags the release, publishes `ghcr.io/ferryman-data/ferryman-{api,worker,scheduler,web}` for `linux/amd64` and `linux/arm64` and the chart as `oci://ghcr.io/ferryman-data/charts/ferryman` (`chart`), lists them in the release's notes (`release-notes`, the images with their digests) and publishes the guide from the tag to GitHub Pages (`docs.yml`, which can also be run by hand for a ref).
  - Merge the release PR only once the Release run of the last merge to `master` has finished and the PR's title, description and version commit name one version: release-please rewrites it after every merge, and one merged mid-rewrite ships under the old number. A version it wouldn't choose is named by a `Release-As: X.Y.Z` footer on an empty `chore` commit.
  - Before merging the release PR, compare it with `git log <last tag>..master` (whole messages: a `BREAKING CHANGE` footer is in a commit's body, which `--oneline` hides): every `feat`, `fix` and `perf` there is an entry in it, every `BREAKING CHANGE` footer is under its breaking changes, and its version is the one they call for.
  - release-please leaves out commits dated before the last release (a branch begun before it and merged after). Rebase such a branch onto `master` before merging it. If one is already merged, name the version with `Release-As`, which sets the number only, and before merging the release PR add the left-out entries and breaking changes by hand in two places: `CHANGELOG.md` on its branch, and its description, which the GitHub release's notes are made from. Do it last: release-please rewrites both on the next merge to `master`.
  - The images, notes and guide wait for the released commit's CI run on `master` (`ci`); `X.Y` and `latest` move only after all four images are pushed (`promote`). A release whose publish failed is finished by running the workflow by hand with its tag, which waits for that commit's CI too and publishes the guide only for the newest release.
- **Pre-push hook:** every clone runs `git config core.hooksPath .githooks`, whose `pre-push` hook refuses pushes to `master`. GitHub's own protection is the ruleset `.github/rulesets/master.json`, ready but not applied: applying it is the owner's step (`.github/rulesets/README.md`).
