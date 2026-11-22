# A limit on runs at once per connection

Issue #465. Decided with the maintainer on 2026-11-22: every "to decide" point of the issue was settled as recommended (recorded under Decisions).

## Intent

Nothing limits how many runs use one database server at a time: total concurrency is the number of worker processes, and each takes the oldest due QUEUED run. Since 0.33.0 the several-tables wizard queues up to 200 first runs against one source in a click, so every worker can be loading from that server at once, and every run queued after the burst waits behind it.

An operator who knows what their server takes sets a limit on its connection. Workers then never run more than that many runs through it at once, and take other pipelines' runs with the capacity left.

## Goals

- A connection can carry a limit: the most runs that read or write through it at one time.
- The limit is exact under any number of workers claiming at once, on Postgres.
- A run held back by a limit does not hold back runs on other connections.
- Someone looking at a QUEUED run can tell it is waiting on a connection's limit, and which.
- A deployment that sets no limit behaves, and costs, as before.

## Non-goals

- No deployment-wide default (`FERRYMAN_*`): it would change what existing deployments do on upgrade.
- No limit per database across connections. Two connections to one server each carry their own.
- No staggering, jitter or priority between first runs and scheduled runs. Oldest first, as now, among the runs that may start.
- No change to how the SLA alert is measured: a run waiting on a limit is late like any other, because the alert is about the age of the data, and the operator chose the limit.
- No new metric. One existing gauge changes what it counts (below).

## Anti-goals

- A check that reads a count and then claims without a guard: two workers would both pass it.
- A claim poll that scans run history, or whose cost grows with it.

## Today (read 2026-11-22)

- `worker/service.py:_try_claim_next_run` reads the ids of the 10 oldest due QUEUED runs (`ix_pipeline_runs_queued`), then tries each with a status-guarded `UPDATE` to CLAIMED plus a `RunClaim` insert, committing on the first that takes.
- A pipeline names its connections as `source_config_id` and `destination_config_id`. One connection may be both.
- `ACTIVE_RUN_STATUSES` includes QUEUED. The runs a worker holds are CLAIMED, RUNNING, STAGED and MERGING.
- A graceful stop and `reclaim_run` put a run back to QUEUED; cancel and the terminal writers end it. All leave the held statuses, so a count of them needs no bookkeeping of its own.
- `api/places.lock_database` is the existing transaction advisory lock: Postgres only, a no-op on SQLite.

## Approaches

1. **Count under a per-connection advisory lock, in the claim (chosen).** The claim transaction takes a transaction advisory lock for each limited connection of the run, counts the runs held through it, and claims only below the limit. The lock is released by the claim's commit or rollback. Exact, no new state, nothing to repair after a crash: a dead worker's run is counted until the stale sweep requeues it, which is right, since it may still be connected.
2. **A slots table** (one row per connection and slot, taken by the claim, unique index as the guard). The database enforces it by constraint, like `uix_pipeline_runs_one_active`, but every path that ends or requeues a run (five terminal writers, graceful stop, reclaim) must free the slot, and a missed one leaks capacity for good. Rejected for that.
3. **Locking the connection rows** (`FOR NO KEY UPDATE`) in place of the advisory lock. Works on the same reasoning, but every claim would then wait on a connection edit and the reverse. Rejected: the advisory lock serializes only claims.

## Design

### The setting

- `connections.max_concurrent_runs`: nullable integer, NULL for no limit. Migration `0039`.
- API: `max_concurrent_runs` on `ConnectionCreate`, `ConnectionUpdate` and `ConnectionOut`. A bounded type in `schemas.py`, 1 to 1000; null clears it. On update it follows `access_roles`: changed only when the field is sent, needs no secrets re-entered, moves no pipeline and restarts none. The audit event names the field, as for any other.
- It needs what a connection edit needs today. No new permission.
- `PATCH ?dry_run=true` checks it and saves nothing, as for every field. Create's audit event is unchanged; an update's names the field.
- Lowering it below the number running stops nothing: it applies to the next claim.

### What is counted

For a connection C, the runs held through it: runs in CLAIMED, RUNNING, STAGED or MERGING whose pipeline has C as `source_config_id` or `destination_config_id`. A pipeline that reads and writes through one connection counts once. The set of four statuses gets a name in `enums.py` beside `ACTIVE_RUN_STATUSES`.

A new partial index on `pipeline_runs (pipeline_id)` over those four statuses (`postgresql_where` and `sqlite_where`, as the table's other partial indexes) keeps the count to the handful of rows workers hold, never the history.

### The claim

`_try_claim_next_run` changes in two places.

1. **The candidate query leaves out runs that cannot start.** It joins the run's pipeline and adds: no connection of the pipeline that has a limit already holds that many runs. With no limited connection in the deployment the added condition finds no rows to test.
2. **Each claim attempt is guarded.** For a candidate whose pipeline has a limited connection, in the claim's transaction and before the `UPDATE`:
   - take `pg_advisory_xact_lock` for each limited connection, in order of connection id, so two claims never wait on each other in a cycle;
   - count the runs held through each;
   - at or over a limit: roll back and try the next candidate;
   - else the status-guarded `UPDATE` and `RunClaim` insert as now, and commit, which releases the locks.

   A candidate with no limited connection is claimed exactly as today, with no lock taken.

The query is the fast path; the locked count is the rule. Because a claim sets CLAIMED under the lock and the count includes CLAIMED, the limit is exact, not approximate.

The lock key is derived from the connection's id, with a prefix that keeps it apart from `lock_database`'s keys. On SQLite no lock is taken and the count still runs, as `lock_database` does.

**Order.** Candidates stay oldest first among the runs that may start. A run is not given a place on one connection while it waits for another, so a run that needs two limited connections starts only at a poll that finds room on both (see Open question).

**The control plane's isolation.** The locked count relies on READ COMMITTED, Postgres's default, which nothing under `engine/src/ferryman` changes: the count is a new statement after the lock is held, so it sees every claim committed before it.

**Cost.** Per poll, with limits set: the candidate query evaluates the condition for each due QUEUED run it passes over until it has 10 that may start, so a poll during a burst of 200 held-back runs tests about that many, each against the small held-runs index. Without limits: one extra join to the pipeline per candidate.

### The queue-age gauge

`ferryman_oldest_queued_run_age_seconds` (`scheduler/service.py`) is "the oldest run a worker could claim now", and the guide's alert on it reads "workers falling behind". It takes the same condition as the candidate query, so a run held by a limit does not raise it: that run waits on the operator's own setting, not on workers. Its row in `docs/site/deployment.md` says so.

### What a waiting run says

- The API's run (`api/runs._serialize`, used by the lists and `GET /runs/{id}`) gains `waiting_on`: null, or `{connection_id, connection_name, limit}` for a QUEUED run that is due and whose pipeline has a connection at its limit (the source's first when both are).
- `_serialize_page` computes it for the page with one query for the limited connections of the page's QUEUED runs and their held counts. A page with no QUEUED run, or a deployment with no limit, adds no query.
- `connection_id` and `connection_name` are given only to someone holding `pipelines:view`; otherwise they are null and the limit alone is returned. `runs:view` does not imply `pipelines:view` (#138), and a run's answer names no place today.
- "Due" is the worker's rule (`scheduled_for` null or not after now), by the API process's clock as the worker uses its own: a retry waiting out its backoff is not waiting on a limit.
- `trigger_run`'s answer goes through the same computation (Run now on a full connection is the case someone looks at). `cancel_run`'s is always null: the run is no longer QUEUED.
- Only runs answered as `RunOut` carry it: the runs lists and `GET /runs/{id}`. `LastRunOut` (the Pipelines list, the pipeline page's summary, the Catalog, Data flow) does not, in this change.
- The catalog's description of QUEUED (`api/catalog.py`, shown by `RunFilters`) becomes "Waiting for a worker, or for room under its connection's limit".
- The SPA shows it wherever it shows a queued run's state (`web/src/lib/runs.ts` and its callers): "Waiting: *name* runs at most *N* at once."

### The SPA's setting

- `ConnectionForm` gets a number field, "Runs at once", empty for no limit, with a hint: "The most runs that use this connection at one time. Empty: no limit." Whole numbers from 1 to 1000; the form refuses anything else before sending.
- The connection's page and list show the limit when set.
- The several-tables wizard's review line about first runs adds, when the source's or the destination's connection has a limit, how many run at a time (the smaller of the two).

### Guide and records

- `docs/site/using.md` (connections), `docs/site/operations.md` (what a waiting run means, that it counts toward the SLA), `docs/site/limits.md` and `docs/site/deployment.md` (the gauge's row and its alert).
- A dated section in `docs/decisions/engine-execution.md`; one rule line in `engine/CLAUDE.md` under Execution and concurrency; `web/CLAUDE.md` if the form gains a pattern; `.github/copilot-instructions.md` if it lists the claim's invariants.
- The route is not new, so `test_route_permissions.py` is unchanged.

## Tests

- **Control plane (SQLite):** the candidate query skips a run on a connection at its limit and returns a newer run on another; a limit of 1 on a source, on a destination, and on a connection that is both; a pipeline using one connection twice counts once; a run handed back to QUEUED, canceled or finished frees the place; NULL limits claim as before; the oldest eligible run is still taken first; a run needing two limited connections is taken at the first poll with room on both, ahead of newer runs; the queue-age gauge ignores a held run; lowering the limit under running runs cancels nothing.
- **Real Postgres (`tests/connectors/`):** many sessions claiming at once against a limit of N never hold more than N; two runs each needing the same two limited connections do not deadlock.
- **API:** create, update, clear; bounds; the field omitted keeps the stored value; `waiting_on` on the lists and on `GET /runs/{id}`, null when not due, not QUEUED or under the limit; its connection null without `pipelines:view`; `trigger_run`'s answer; no added query for a page without QUEUED runs.
- **Migration:** `test_migrations.py` matches the model.
- **SPA:** the form's field and its refusal; the waiting text; the wizard's line.

## Decisions (2026-11-22, the issue's open points)

| Point | Decision |
|---|---|
| The limit's home | The connection. No deployment setting. |
| Per connection or per database | Per connection. |
| Which side | Both: one count per connection of runs that read or write through it. |
| Enforcement | Advisory lock, count, then claim, in the claim's transaction. |
| The 10-candidate query | The query leaves out runs whose connection is at its limit. |
| SLA | A waiting run counts as late. |
| First runs yielding | Not in this change. |

## Open question (the maintainer's)

**A run that needs two limited connections can be passed over repeatedly.** It is a candidate only at a poll that finds room on both its connections. While it waits for one, newer runs that need only the other may take that one's places, and the reverse, for as long as that pattern holds. Oldest-first makes it the first taken whenever both have room, and a run finishing frees a place on both of its connections at once, so the common case (every run through one source and one warehouse) does not starve. It is still not ruled out.

- *As written (recommended):* accept it, and say so in the guide.
- *Alternative:* strict queue order per limited connection: a run may start only if it is among the oldest due runs waiting for each of its connections, up to the room each has. No starvation; a place can then stand idle while the run ahead waits on its other connection, and the candidate query must rank the waiting runs of each limited connection on every poll.

## Calls made after the builder check (the designer's, to be checked)

- The queue-age gauge leaves out runs held by a limit.
- A connection's name in `waiting_on` needs `pipelines:view`.
- `waiting_on` only on `RunOut`, not on `LastRunOut`.
- QUEUED's catalog description changes.

## Left to the builder

- The exact SQL of the candidate condition, provided it uses the held-runs index and adds nothing for an unlimited deployment.
- The lock key's derivation.
- Where in each SPA page the waiting text and the limit sit, following the pages' existing rows.

## Known and accepted

- The Postgres race is tested only under `tests/connectors/`; the SQLite suite covers the count, not the lock.
- Per connection, not per server: an operator with several connections to one server sets each.
- A burst still occupies the queue's head; with a limit set it no longer occupies the workers.
