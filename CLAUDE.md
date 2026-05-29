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

## Project-Specific Configuration

### Tech Stack

- **Language:** Python 3.12 (pinned via `engine/.python-version`)
- **Package manager:** `uv` — use `uv run`, `uv add`, `uv sync`. Never `pip`.
- **ORM:** SQLAlchemy 2.0 — use `session.scalars(sa.select(...))`, not legacy `session.query(...)`
- **Migrations:** Alembic (`engine/alembic/`) — dialect-agnostic types (`sa.JSON`, `sa.Uuid`), not PostgreSQL-specific (`JSONB`, `UUID(as_uuid=True)`)
- **Config:** pydantic-settings with `DATAROUTE_` env prefix (`engine/src/dataroute/config.py`)
- **Testing:** pytest + pytest-mock + pytest-cov
- **Database:** PostgreSQL in production; SQLite in-memory for tests (via `Base.metadata.create_all`, NOT Alembic)
- **Containerization:** Docker with uv (`ghcr.io/astral-sh/uv:latest`), `Dockerfile.worker` and `Dockerfile.scheduler`

### Established Patterns

**Project layout:** `engine/` is the Python package root. Source lives in `engine/src/dataroute/`, tests in `engine/tests/`. Use `src/` layout (`hatchling` build backend).

**DB models:** All in `engine/src/dataroute/db/models/`. Use `mapped_column` with explicit `sa.*` types. Timestamps need both `default=lambda: datetime.now(timezone.utc)` (application) and `server_default=sa.func.now()` (DB-level). No FK from `pipelines.active_run_id` → `pipeline_runs` (circular dependency — left as plain UUID with no DB constraint).

**Enums:** All project enums in `engine/src/dataroute/enums.py` as `str, enum.Enum` so values serialize as strings. Include `TERMINAL_RUN_STATUSES` and `ACTIVE_RUN_STATUSES` frozensets there.

**Connectors:** Abstract base classes in `engine/src/dataroute/connectors/base.py`. Concrete sources go in `connectors/sources/`, destinations in `connectors/destinations/`. Registry (`connectors/registry.py`) auto-discovers them; filter out abstract subclasses via `getattr(attr, "__abstractmethods__", None)`.

**Concurrency model:**
- Worker claim: `_try_claim_next_run` selects QUEUED candidates, then `_attempt_claim` inserts `RunClaim(run_id PK)`, flushes, updates the run to CLAIMED, and `commit()`s — each attempt is its own transaction. `IntegrityError` = already claimed → `rollback()` and try the next candidate. (Savepoints via `session.begin_nested()` are used by the scheduler's `_try_insert_run`, not here.)
- Scheduler dedup: partial unique index on `(pipeline_id, scheduled_for WHERE scheduled_for IS NOT NULL)`. Use `IntegrityError` + rollback in `_try_insert_run`.
- `Pipeline.active_run_id` — column exists, clear-sites exist, but nothing sets it in v1. Known gap; single-scheduler deployment makes it safe for now.

**Two-phase execution:** QUEUED → CLAIMED → RUNNING → STAGED → MERGING → SUCCEEDED. Terminal: SUCCEEDED, FAILED, CANCELLED. The worker writes all extracted records to a staging table before MERGE — never delete from final table during extraction phase.

**Hashing:** `compute_record_key` (SHA-256 of sorted PK values via `normalize_value`) and `compute_content_hash` (SHA-256 of sorted non-PK, non-null values). Both in `records.py`. `normalize_value` handles bool → "true"/"false" BEFORE int check.

**Type hints:** Use `X | None` not `Optional[X]`. Use `uuid.UUID | None` not `Optional[uuid.UUID]`.

**Comments:** Write no comments unless explaining a non-obvious invariant. No docstrings.

### Key Constraints

- No Celery, Redis, or external message brokers — DB-backed queue only.
- No `pip`, `poetry`, `virtualenv` — `uv` only.
- No cron expressions — schedule types are `SLA_DRIVEN`, `FIXED_INTERVAL`, `MANUAL`.
- SQLite-compatibility required for tests — use dialect-agnostic types in models and migrations. SQLite returns naive datetimes from `DateTime(timezone=True)` columns; normalize when comparing with `datetime.now(timezone.utc)`.
- No `batch.clear()` after `iter(batch)` — creates an empty iterator. Use `batch = []` to start a new list.
- Tests use `Base.metadata.create_all(engine)` with SQLite in-memory, never Alembic migrations.

### Testing Requirements

- Every new module must have a corresponding test file.
- Tests use SQLite in-memory fixtures defined in `engine/tests/conftest.py` (`db_engine`, `session`, `tenant`, `source_config`, `dest_config`).
- Connector tests use concrete subclass implementations, not mocks of the ABC.
- Worker/scheduler tests mock only external boundaries (connectors, time). DB operations use the real SQLite session.
- All tests must pass before any commit: `uv run pytest tests/ -q`.

### Commands

```bash
# test
cd engine && uv run pytest tests/ -q
cd engine && uv run pytest tests/ -v --tb=short   # verbose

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
```
