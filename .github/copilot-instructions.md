# Reviewing Ferryman

Ferryman moves tables between databases on a schedule, through a database-backed queue: `engine/` (Python: engine, worker, scheduler, FastAPI API), `web/` (React SPA), `docs/site/` (the user and operator guide).

The rules are in `CLAUDE.md` (everywhere), `engine/CLAUDE.md` and `web/CLAUDE.md`, and their reasons in `docs/decisions/`. Those files are the source; this one only says what to look for first. Where they disagree, they win.

## Flag first: data loss and security

- **A write that can duplicate a row on retry.** Every write dedups on the pipeline's primary key (`ON CONFLICT (pk)`); delivery is at-least-once.
- **A key taken on trust.** On a source that declares keys (PostgreSQL, SQL Server, MySQL), a key it can't prove unique runs only once accepted (`unverified_key`), in place of a declared key only with `pipelines:override_key`, and never with `CDC` or `CHANGE_TRACKING`.
- **A lossy column written unasked.** A column the destination holds less of (`lossy_columns`, `SchemaChanges.data_loss`) is written only once accepted (`data_loss_acknowledged`); a run that finds one nobody accepted ends `CONFIG_ERROR` before it alters the table or stages a row. A new type mapping that loses data must be listed there.
- **A read that can skip rows.** An incremental boundary is `>=` for MERGE and REPLACE and `>` for APPEND; a capped read resumes after its last row's (cursor, key). Any new path that reads strictly past a watermark must show that every row at it was read.
- **A run's write that isn't fenced on its `claim_token`**, or a terminal status written without `alerts.record_run_finished` in the same transaction.
- **A run queued or claimed through a connection that is paused or disabled**, or a pipeline's status written because its connection's changed (`connection_state`).
- **A connection check that writes**: an `access_checks()` that creates, alters or inserts to find out what it may do, or a check route that stores a secret or holds a lock while it connects.
- **A claim that counts a connection's runs without `run_limits.lock`**, or a second way of deciding which queued runs may start beside `run_limits.may_start()`.
- **A failure misclassified.** `PipelineConfigError` is `CONFIG_ERROR`, never retried; anything else is FAILED and retried.
- **The tenant taken from the request** (a body, path, query or header) instead of the signed-in user or the API key; a route that checks a role instead of a permission; a way to make or take over an Admin without being one; a route that changes or runs a pipeline without `connection_access.require_pipeline_use`, or a connection's use decided by a role instead of a team (`connection_access.can_use`); a new route missing from `engine/tests/api/test_route_permissions.py`.
- **A secret stored, logged or returned**, or a `kv:` or `store:` ref resolved outside an `x-secret` field. A secret store's value cached, or read for a name the store doesn't give out (`secret_stores.Reader`). A traceback leaving Ferryman (alerts send `alerts.headline` only).
- **`ferryman apply` doing something destructive without its flag** (a restart, a replacement, a delete), dropping a table, or pruning an object a document was `previously` named.
- **The `ferryman` command (`ferryman/cli`) reaching past the API** (a session, a model, `Settings`), or a secret's value in a file, a message or an error it prints: a file names a secret as `{ env: NAME }` and nothing reads it back.
- **A parameter's value in SQL text**: a job parameter's value formatted, concatenated or interpolated into a statement, or a destination's reading expression that depends on the value, in place of a value held on the session (`parameters.render`, `run_sql`); a job's parameter definitions changed without `jobs:sql`; a run's parameter values written to the audit log.
- **A job's SQL step widened**: a step's SQL or connection added or changed, or its retries raised, without `jobs:sql` and the use of that connection, `jobs:sql` made grantable to a key, a SQL step retried when its author gave it no retries, run on the control-plane server, or its database's error sent in an alert.
- **A job step's attempt queued outside `jobs.advance`**, a second rule for a paused pipeline (it holds its step; only a disabled one fails the job run), a job run that moves past a capped pipeline before a run has read to the end, or a retry that reopens a finished job run instead of starting a new one.
- **A rollback that discards more than the failed step**: cleanups run in a savepoint.
- **Single sign-on that widens who gets in**: a user created or a role set from a claim, an email the provider calls unverified matched to a user, an ID token accepted under `HS*` or `none`, or a landing address taken from the request instead of `sso.local_path`.

## Then: drift

- Code changed on one side of a pair in `CLAUDE.md`'s "Change one, change the other" without the other (the strategy matrix, permissions, the naming rule, the paired functions).
- A second way of doing something the project already does one way.
- A new service, or a setting every deployment needs, in the compose files without the Helm chart (`deploy/helm/ferryman`), or the reverse; a secret the chart creates or defaults.
- Behavior changed without `docs/site/` changing with it; a new `Settings` field without its row in `docs/site/configuration.md`.
- A test skipped, retried or loosened to pass.

## Conventions

- Python: `X | None`, SQLAlchemy 2.0 `session.scalars(sa.select(...))`, no docstrings, comments only for a non-obvious invariant.
- SPA: no `title` attributes, design tokens only (no literal colors or spacing), every API call through `api/client.ts`.
- SPA: a UI change follows `DESIGN_SYSTEM.md` (Soft Glass): an existing component reused or extended before a new one, no other UI framework or visual style, no shadow, gradient or blur that is not a token.
- US English in code, UI, API messages and the guide.
- Commits are conventional (`fix:`, `feat:` …), one per change; a pull request's title is a plain sentence.

Comment on what is wrong and why, with the rule or the failure path. Skip style points the formatters and linters (Prettier, ESLint, Stylelint, ruff, mypy) already enforce.
