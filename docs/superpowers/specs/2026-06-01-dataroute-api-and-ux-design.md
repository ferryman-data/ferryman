# DataRoute API + Web UX — Design

**Date:** 2026-06-01
**Status:** Approved (pending implementation plan)
**Scope:** First external interface for the engine — a FastAPI service and a React SPA
for self-service pipeline authoring, connection management, and run monitoring.

## Goal

Today the only way to create a pipeline or see a run is to write rows to the
control-plane Postgres by hand — there is no API and no UI. Build:

1. A **FastAPI** service exposing the control plane (auth, connections, pipelines, runs,
   a connector catalog, pre-flight validation).
2. A **React SPA** — an internal, self-service admin console for a mixed audience.

The engine itself (worker, scheduler, connectors, data model) is unchanged except for two
small, named additions (§9).

## Decisions (settled in brainstorming)

- **Audience:** mixed technical + non-technical, internal self-service. The UX is a
  **guided wizard with guardrails**, but **not dumbed down** — it leans administrative /
  technical (dense tables, status pills, monospace identifiers). The lever for the
  non-technical half is **inline education** (ⓘ tooltips on every meaningful option),
  not hiding options.
- **v1 scope:** Connection management · Pipeline authoring wizard · Run monitoring &
  history. **Out:** manual "run now" trigger (see §10), RBAC, a metrics dashboard.
- **Auth:** app login + **team/tenant isolation**. `tenant_id` is derived from the
  session server-side and injected into every query; never client-supplied. No
  fine-grained roles in v1.
- **Stack:** FastAPI (REST, OpenAPI) + React SPA typed against the OpenAPI schema.
- **Secrets:** user-entered credentials persist in an **encrypted control-plane table**
  (§8), referenced from configs via the existing `kv:` indirection.

## Architecture

```
  React SPA  ──HTTP/session──▶  FastAPI service ──▶  Control-plane Postgres
                                     │                 (pipelines, runs, configs,
                                     │                  tenants, + secrets table)
                                     ├─ connect()/discover()/list_streams()/test
                                     │   against user source & destination DBs
                                     │   (so the API image carries connector drivers)
                                     └─ reuses connectors/validation.py, the registry,
                                        and the connector classes directly (in-process)

  Worker / Scheduler  ──▶  same control-plane DB   (unchanged; pick up rows the API writes)
```

The API is a new top-level package `dataroute.api` (peer of `worker`/`scheduler`),
sharing the db models, enums, connector registry, and validation. It uses the same
**sync SQLAlchemy** session pattern as the engine. The worker/scheduler are untouched —
they simply consume the pipeline/run/config rows the API creates.

## Information architecture (UX)

**Left sidebar** (admin layout, not a top header), sections:

- **Overview** — landing. A *dense* status summary (not a fluffy dashboard): health tiles
  (succeeded/failed in 24h, pipeline count), recent-runs feed, and a failing-pipelines
  list. Built from the same run/status components used elsewhere.
- **Pipelines** — dense table (name [monospace], source→dest, read strategy + write mode
  pills, schedule, last-run status, row counts) with search/filter and **+ New pipeline**.
  Row → pipeline detail.
- **Connections** — list + create/edit/test source & destination connections.
- **Runs** — global run feed (the pipeline-detail runs table plus a Pipeline column) for
  cross-pipeline triage.

Sidebar footer: team selector + signed-in user.

## Authoring wizard (the core)

Six steps; **each step's choices constrain the next** so an invalid pipeline cannot be
built. Invalid options are **disabled with the reason shown inline** (chosen over hiding —
it teaches the strategy/mode matrix). Every meaningful option has an ⓘ tooltip.

1. **Source & table** — pick a source connection (or **+ new connection** inline → the
   connection form). `list_streams()` lists its tables → pick one → live column preview
   (name + type) from `discover()`. The connection is **tested** before proceeding.
2. **Read strategy** — FULL_LOAD / INCREMENTAL / CDC, each tooltipped. Conditional:
   INCREMENTAL reveals a **cursor-column** picker (from step 1's columns); CDC is offered
   **only if the source connector supports it** (`supported_strategies`) and shows a
   prerequisites note.
3. **Destination & target table** — destination connection + target `schema.table` (may
   pre-exist or be created). Tooltip notes DataRoute adds `_extracted_at`, widens types,
   never drops columns.
4. **Write behavior** — write mode (MERGE/APPEND/REPLACE) + delete handling
   (IGNORE/HARD_DELETE) + **primary key** columns (required — the dedup key).
   **Matrix enforced live:** CDC locks write mode to MERGE; REPLACE only under FULL_LOAD;
   HARD_DELETE only under FULL_LOAD or CDC; PK uniqueness checked at source
   (`has_unique_key`) → warn if unverifiable, block if duplicate.
5. **Schedule** — FIXED_INTERVAL or SLA_DRIVEN. (MANUAL omitted in v1 — see §10.)
6. **Review & create** — full summary + a server-side **pre-flight** (`POST
   /pipelines/validate`: capability validation + source PK check + connection test) runs
   *before* save, so failures surface here, not on the first scheduled run.

The wizard renders fields, tooltip copy, and the matrix-disabling **from the catalog
API** (§ below) — a single source of truth — and re-validates server-side at review.

## API surface (FastAPI, REST, session auth, every query tenant-scoped)

**Auth**
- `POST /auth/login`, `POST /auth/logout`, `GET /me` (user + team/tenant).

**Catalog** — the single source of truth for wizard forms, tooltips, and the live matrix.
- `GET /catalog/connectors` → per connector: `name`, `role`, `config_schema`,
  `supported_strategies/write_modes/delete_strategies`.
- `GET /catalog/options` → every enum (read strategy, write mode, delete strategy,
  schedule type) **with human descriptions** (tooltip copy) **and the matrix constraints
  as structured data** (e.g. `REPLACE→requires FULL_LOAD`). The client disables-with-reason
  from this; the server re-validates authoritatively.

**Connections** (reusable source/destination configs, tenant-scoped)
- `GET/POST /connections`, `GET/PATCH/DELETE /connections/{id}`
- `POST /connections/{id}/test` → `connect()` + a trivial probe → ok / structured error
- `GET /connections/{id}/streams` → `list_streams()`
- `GET /connections/{id}/streams/{stream}/schema` → `discover()` → columns + types +
  not_null, plus `has_unique_key` for PK validation.

**Pipelines** (tenant-scoped)
- `GET/POST /pipelines`, `GET/PATCH/DELETE /pipelines/{id}`
- `POST /pipelines/validate` → pre-flight; field-level errors; reuses
  `connectors/validation.py`.

**Runs**
- `GET /runs` (global, filter by pipeline/status), `GET /pipelines/{id}/runs`,
  `GET /runs/{id}` (status, timestamps, `records_*`, `error_message`).

`test`/`streams`/`schema` call real connector methods against live user databases —
synchronous with a timeout guard. Run monitoring polls (`GET /runs`) on an interval; no
websockets/SSE in v1.

## Secret store

User-entered credentials never live in the config JSON. New control-plane table
`secrets(tenant_id, key, ciphertext, created_at)`; **app-level encryption**
(Fernet/AES-GCM) with a key from env/KMS. On connection create, the API stores the secret
encrypted and writes a `kv:<key>` reference into the config. A new
**`DbSecretResolver`** (sibling to `EnvSecretResolver` in `dataroute/secrets.py`) reads
and decrypts in the worker at run time. This is the minimal, isolated slice of the
deferred engine-wide secret-backend work — intentionally not bolted onto a connector.

## Engine additions required (small, named)

1. **`BaseSource.list_streams() -> list[str]`** — connectors can `discover(stream)` one
   table but cannot list tables; the wizard's table picker needs it. Implement on
   `PostgresSource` (information_schema/pg_catalog) and `AzureSqlSource`
   (`INFORMATION_SCHEMA.TABLES`). Default raises/returns empty for sources that can't.
2. **`DbSecretResolver`** in `dataroute/secrets.py` + the `secrets` table + an Alembic
   migration.
3. **Catalog metadata** — human descriptions for the enums and the matrix constraints as
   structured data. Lives in the API layer (`dataroute.api`), derived from the engine's
   capability declarations + a copy table; the engine core stays free of UI copy.
4. The **API service image** carries the same connector drivers as the worker (psycopg2,
   pyodbc/msodbcsql18) because `test`/`streams`/`schema` run real `connect()`/`discover()`.

## Run monitoring / triage

The status taxonomy is surfaced explicitly (it's the whole point of triage):
`QUEUED → CLAIMED → RUNNING → STAGED → MERGING → SUCCEEDED`; terminal `SUCCEEDED`,
`FAILED` (retryable — show attempt N of `max_retries`), `CONFIG_ERROR` (terminal — user
must fix config), `CANCELLED`. Failed runs expand to `error_message` (traceback) + retry
state; CONFIG_ERROR shows the config problem and that it won't retry.

## Data model

Reuses existing models (`Pipeline`, `PipelineRun`, `SourceConfig`, `DestinationConfig`,
`RunClaim`, tenant). **New:** `secrets` table (§8). "Connection" in the UI = a
`SourceConfig` or `DestinationConfig` row. No schema change to pipelines/runs.

## Error handling

- API validation errors → 4xx with field-level detail (Pydantic models).
- Connector `test`/`discover` failures → structured error payload (message, not a raw
  traceback) with a timeout guard for slow/unreachable databases.
- `PipelineConfigError` from pre-flight → surfaced as field errors at the review step.
- Auth failures → 401; cross-tenant access → 404 (don't leak existence).

## Testing

- **API:** FastAPI `TestClient` against the SQLite in-memory control-plane (the engine's
  existing test pattern); auth/tenant-scoping, CRUD, catalog shape, validate endpoint
  (reusing `validate_capabilities`), run listing.
- **Connector-touching endpoints** (`test`/`streams`/`schema`): real Postgres via
  testcontainers (mirrors existing connector tests); Azure SQL paths skip without
  pyodbc+Docker.
- **`list_streams` / `DbSecretResolver`:** unit + real-DB tests alongside the existing
  connector/secret tests.
- **React:** component tests for the wizard's matrix-disabling logic and catalog-driven
  form rendering.

## Deployment

- New `Dockerfile.api` (FastAPI + uvicorn) carrying the connector drivers (reuse the
  worker image's driver layer).
- React build served as static assets (separate container or CDN); session cookie + CORS
  config between SPA and API.
- A new `dataroute-api` entry point.

## Implementation phasing

Large enough to build in phases, each independently testable and mergeable:

1. **Engine additions** — `list_streams()` on both sources, `secrets` table + Alembic
   migration + `DbSecretResolver`. No API/UI; covered by the existing test patterns.
2. **API service** — `dataroute.api` package: auth + tenant scoping, catalog, connections
   (incl. test/streams/schema), pipelines (+ validate), runs. `Dockerfile.api`.
   Verifiable via `TestClient` independent of any UI.
3. **React SPA** — IA/sidebar shell, the catalog-driven wizard with the live matrix,
   connections, run monitoring/triage.

## Out of scope / deferred

- **Manual "run now"** and therefore `MANUAL` schedule type in the wizard (CDC self-seeds
  via bootstrap, so it isn't needed to seed CDC). Easy fast-follow: a run-now button on
  pipeline detail + `POST /pipelines/{id}/runs`.
- RBAC / roles (auth is login + tenant isolation only).
- The Overview "dashboard B" richness beyond the dense summary.
- External secrets backend (Vault/cloud KV) — the encrypted-table resolver is the v1 slice.
- Real-time run updates (SSE/websockets) — polling in v1.
- Multi-column incremental cursors; non-Postgres CDC — pre-existing engine deferrals.

## Open questions for review

- Encryption key management: env var vs KMS for the secret table key — confirm the v1
  expectation.
- Login mechanism: local credential store vs an existing internal SSO/identity provider —
  "app login" was chosen but the identity source isn't pinned.
- Should `Edit config` on an existing pipeline re-run the full wizard, or a flat form?
  (Leaning flat form for edits, wizard for create.)
