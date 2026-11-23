# A connection can be paused or disabled

Issue #484. The maintainer's decisions (2026-11-22) are on the issue and repeated under Decided. Built before #288 (the check before a connection is created or edited), which changes the same form and page.

## Intent

For a maintenance window, or while credentials are replaced, one action stops everything that runs through a connection, and one brings it back. Today each pipeline on it is paused by hand, and a pipeline created meanwhile runs.

## Decided

- A connection is **active, paused or disabled**, and holds that state itself. Pause and resume, disable and enable.
- **Paused:** nothing runs through it; pipelines can still be created on it.
- **Disabled:** nothing runs through it; no pipeline can be created on it.
- A **pipeline keeps its own status**. One already paused or disabled stays so when the connection comes back.
- **Runs in progress finish.** No further run is queued or started.
- **Queued runs stay queued**, unclaimed, and start when the connection is active again.
- **No manual run** unless both of a pipeline's connections are active.
- **Who:** whoever may edit the connection (`connections:update`), under the access check of any other edit. Not `connections:use`, not `pipelines:operate`.
- **Shown:** a held pipeline shows Paused (Disabled, for a disabled connection) on the Pipelines page; a queued run waiting on one shows that badge, not Queued.
- **The SLA leaves held time out,** as it does a pipeline's own pause. No alert while held, none for the held time after.
- **A pipeline due when its connection comes back is queued at once,** and those runs start as the connection's limit on runs at once allows (#465).
- **Audit:** every change of a connection's state.

## Today (read 2026-11-22)

- A connection has no state (`db/models/connection.py`). Migration `0041` is next.
- The scheduler makes one pass per tick over ACTIVE pipelines, with no join to connections (`scheduler/service.py:255`), and queues a run when `upcoming_run`'s time has come (`evaluator.py:76`). An overdue pipeline is queued on the first tick after it is resumed, ten seconds at most, with no code of its own.
- Runs are created in two places: the scheduler (`_try_insert_run`) and `api/runs.trigger_run`, which refuses only a DISABLED pipeline and never reads the connections.
- The worker's candidates and the queue-age gauge take `run_limits.may_start()`; the claim is a status-guarded `UPDATE` after `has_room`, which reads only connections that have a limit.
- `check_sla` selects ACTIVE, SLA-driven pipelines once a minute, first closing without a word any open SLA alert whose pipeline is not ACTIVE; it measures from the later of the last success and `sla_since`, which `set_status` moves when a pipeline becomes active.
- A queued run that is due counts as "a run in progress" to other guards: a connection edit that moves pipelines, a pipeline's delete and a behavior edit are refused while there is one, and cancel only a retry not yet due.
- A run's `waiting_on` is `{connection_id, connection_name, limit}` with `limit` required.

## Approaches

1. **A state on the connection, read where runs are queued and claimed (chosen).** The scheduler's pass and the claim leave out a pipeline whose connection is held; nothing is written to any pipeline.
2. **An action over the pipelines** (pause each, remember which). Rejected by the decisions: a pipeline created afterward would run, and resuming needs the list of what was paused.
3. **Both a state and a copied status on each pipeline.** Two sources of truth for "may it run".

## Design

### The state

- `connections.status`: ACTIVE, PAUSED or DISABLED (`enums.ConnectionStatus`), ACTIVE by default. Migration `0041`.
- Transitions as a pipeline's (`_TRANSITIONS`): pause from active or paused; resume from active or paused; disable from any; enable from active or disabled. Repeating one is not an error.
- Four routes, `POST /connections/{id}/pause`, `/resume`, `/disable`, `/enable`, each needing `connections:update` and `require_use`, checked again under the connection's row lock as an edit's is. Each answers the connection. Rows for `test_route_permissions.py`.
- `ConnectionOut.status`. Create and update don't take it: only the four routes change it.
- Audit: `connection.pause`, `connection.resume`, `connection.disable`, `connection.enable`, after the commit, as the pipeline's four.

### What "held" means

A pipeline is **held** when its source or its destination connection is not ACTIVE. One rule, `connection_state.held(...)`, in a module of its own beside `run_limits`, used by everything below. Disabled wins over paused when both hold it; the source's is named when both are in the same state.

### Nothing new starts

- **Scheduler:** the pass's query leaves out held pipelines (one join, not a read per pipeline). So no scheduled run, no retry and no next part of a capped read is queued while held: a run in progress that fails during the hold has its retry queued once the connection is back.
- **Run now** (`trigger_run`): 409 naming the connection, "Orders DB is paused: nothing runs through it until it is resumed."
- **Claim:** `may_start()` gains "no connection of the run's pipeline is held", and the claim's guarded `UPDATE` carries the same condition, so a run is claimed only if its connections are active as that statement sees them. No lock: a claim that lands just before a pause commits is a run that started just before the pause, and finishes.
- **Queue-age gauge:** follows `may_start()`, so a held run is not "workers falling behind".
- Nothing cancels a queued run. The stale sweep can still put a held run back to QUEUED, where it stays.

### Coming back

Resume and enable change the connection's row and, in the same transaction, set `sla_since` to now on each ACTIVE pipeline that the connection was holding and that is no longer held (its other connection may still hold it). The next scheduler tick queues every pipeline whose time has come; they start as `may_start()` and the limit allow. No queueing code of its own: "at once" is the next tick.

### The SLA and alerts

- `check_sla` leaves out held pipelines, and its opening step also closes, without a word, an open SLA alert whose pipeline is held.
- The guarded raise re-reads that neither connection is held, as it re-reads the pipeline's status.
- A failure alert is unchanged: it is raised by a run that failed for good, and a held connection queues no run.

### No pipeline on a disabled connection

`create_pipeline` refuses one whose source or destination is DISABLED (409), under the lock it already takes on both connections; `validate_pipeline` answers it among its errors. A paused connection is allowed, and the new pipeline waits with the rest.

### What is answered

- **Pipeline** (`PipelineOut`, list and detail, and `/flow`): `status` stays the pipeline's own. New `held_by`: null, or `{connection_id, connection_name, state}`; `next_run` is null while held. The list's `status` filter stays on the pipeline's own status.
- **Run** (`RunOut.waiting_on`): gains `reason`, one of `limit`, `paused`, `disabled`; `limit` becomes null unless the reason is `limit`. A held connection is reported before a full one. The connection is named only for a caller holding `pipelines:view`, as now. A client that read `limit` as always a number must take null: said in a `BREAKING CHANGE` footer.

### The app

- **Connections list and edit page:** a status tag beside the name when not active, and Pause/Resume and Disable/Enable actions as `PipelineActions` has them, for whoever may edit the connection. Each asks first (`ConfirmDialog`), naming how many pipelines it holds; resume and enable say how many are due and, with a limit, how many go at a time.
- **Pipelines list and a pipeline's page:** a held pipeline shows the Paused or Disabled pill, with the connection's name beside it. The pipeline's own Resume or Enable is not offered for a hold that is the connection's; Run now is disabled with the reason.
- **Runs:** a queued run with `waiting_on.reason` of `paused` or `disabled` shows that badge, and its line says "Waiting: Orders DB is paused".
- **Wizards:** a disabled connection is listed and can't be chosen, with the reason; a paused one can, with a line saying its pipelines wait.
- **Catalog and Data flow:** a held pipeline takes the same standing as a paused or disabled one (`dataFlow.standing`).

### Guide and records

`docs/site/using.md` (connections, pipelines, runs), `operations.md` (maintenance windows, the SLA, what resumes), `docs/decisions/engine-execution.md`, the rule lines in `engine/CLAUDE.md` and `web/CLAUDE.md`, `.github/copilot-instructions.md`, and `web/src/lib/audit.ts` for the four events.

## To confirm with the maintainer

1. **Edits and deletes while runs are held.** A queued run that is due counts as "in progress", so today these are refused while one exists: a connection edit that moves its pipelines (another host or database, the maintenance case itself), a pipeline's delete, and an edit of a pipeline's behavior. Proposed: a queued run held by a connection is treated as a waiting retry is, and those three cancel it and go on. The alternative is to refuse them until the connection is back.
2. **A run that was in progress and fails for good during the hold** raises its failure alert as now. Proposed: yes; "no alerts while held" is read as the SLA's. The alternative suppresses it, and the failure is then seen only on the pipeline.
3. **The Pipelines list's status filter** stays on the pipeline's own status: filtering for Paused does not list pipelines held by a paused connection (they show the pill, with the connection's name). The alternative makes the filter follow what is shown.

## Tests

- **State and routes:** each transition and its refusal; permissions (not `connections:use`, not `pipelines:operate`); the access check on a restricted connection; the audit events.
- **Scheduler:** a held pipeline queues no scheduled run, retry or continue; an overdue one is queued on the tick after resume or enable; a pipeline held by its destination alone is held; one whose other connection is still held stays held.
- **Claim:** a held run is not a candidate and its claim is refused; it is claimed once the connection is active; a run in progress is untouched. On real Postgres: a pause committing while claims are made leaves no run claimed after it.
- **Run now:** 409 naming the connection.
- **SLA:** no alert while held; an open one closed without a word; `sla_since` moved on resume, only for active pipelines no longer held; no alert for the held time.
- **Create and validate:** refused on a disabled connection, allowed on a paused one.
- **Answers:** `held_by`, `next_run` null, `waiting_on.reason` and its names with and without `pipelines:view`.
- **App:** the actions and their dialogs; the pills; Run now's reason; the waiting line; the wizards' pickers. An end-to-end pass: pause, see a queued run held, resume, see it run.
- **Migration:** `test_migrations.py`.

## Left to the builder

- The module's name and the SQL of the held condition, provided the scheduler's pass and the claim add no read per pipeline.
- The actions' icons and where the tag sits, following `PipelineActions` and the list's existing tags.
