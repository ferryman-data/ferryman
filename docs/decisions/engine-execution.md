# Engine: concurrency, execution, failure classification, the strategy matrix

Moved verbatim from CLAUDE.md on 2026-10-24. This is the record of why things are the way they are: measurements, incidents, review findings (`review M-14`, `UX review UX-08`) and the history behind each rule. Sessions don't load it and it is not kept current: the rules are in `CLAUDE.md`, `engine/CLAUDE.md` and `web/CLAUDE.md`, and the code has the final word. Record a new decision as a dated section at the end of the file it belongs to, rather than rewriting an old one.

**Concurrency model:**
- Worker claim: `_try_claim_next_run` selects QUEUED candidates; `_attempt_claim` runs a **status-guarded** `UPDATE pipeline_runs SET status=CLAIMED WHERE id=:id AND status=QUEUED` and treats `rowcount != 1` as "lost the claim" (rollback, try next) — this is the real gate and prevents re-claiming a terminal run whose `RunClaim` row was already deleted.
  It then inserts `RunClaim(run_id PK)` (cross-worker gate; `IntegrityError` → rollback/skip) and commits.
  Each attempt is its own transaction.
  (Savepoints via `session.begin_nested()` are used by the scheduler's `_try_insert_run`, not here.) The claim also sets a fresh **`pipeline_runs.claim_token`** (uuid4, migration `0007`).
- **Claim fencing:** every executor write to its run — each status transition, `error_message`, `checkpoint_data` — is `UPDATE … WHERE id=:id AND claim_token=:mine` (`RunExecutor._set_run`), and the claim delete is conditioned the same way (`heartbeat.owns_run`).
  `rowcount != 1` means the claim was revoked → `_ClaimLost`: the executor stops, writes **no** status and deletes **no** claim (both now belong to whoever re-claimed the run).
  Fence on the token, never `worker_id`: it defaults to the hostname, which two workers on one host share.
  Never write a run's status via ORM attribute assignment in the executor — that is an unfenced by-PK update.
- **Heartbeat:** `worker/heartbeat.py` `ClaimHeartbeat` refreshes `run_claims.claimed_at` every `Settings.worker_heartbeat_seconds` (default 30) from **its own thread and connection** for the whole of `execute()`, because a merge is one statement that can outlast the stale-claim threshold — the old per-extract-batch heartbeat let the sweeper re-queue live runs mid-merge (and mid-prepare).
  `Settings` rejects a heartbeat ≥ `stale_claim_threshold_seconds`.
  A beat that matches no row sets `lost`, which the extract loop checks between batches.
  Tests that construct `RunExecutor` without `heartbeat_interval_seconds` get no thread (in-memory SQLite gives a second connection an empty database); heartbeat/executor-thread tests use a file-backed SQLite engine.
- **Cancel** (`POST /runs/{id}/cancel`, `api/runs.py:cancel_run`; the SPA's `RunsTable` offers it on active runs when the page passes `onCancelled`): a guarded update to `CANCELLED` that clears `claim_token` and deletes the claim, so a worker executing the run stops at its next fenced write or heartbeat without writing.
  Best effort: a merge already in flight on the destination still commits.
  CANCELLED is terminal and never retried (review M-18).
- **Stale-claim sweep** (`SchedulerService._sweep_stale_claims`) and `startup_cleanup` both reclaim through `worker/cleanup.py:reclaim_run` (`startup_cleanup` takes only this worker's runs whose claim is older than `grace_seconds`, `2 × worker_heartbeat_seconds` from `__main__` — `worker_id` defaults to the hostname, which two worker processes on one host share, and matching on it alone re-queued the live sibling's run mid-merge; a predecessor that died inside the grace period is left to the sweep): a guarded `UPDATE … WHERE claim_token=<read> AND status IN active` (an owner that commits a terminal status between the read and write wins) that clears `claim_token` to revoke the old owner's fenced writes.
  **A reclaim counts as an attempt** (`attempt + 1`); once `attempt > max_retries` the run ends FAILED ("worker stopped responding") instead — a run that killed its worker every time (OOM) used to be re-queued forever (review M-18).
  A deploy's SIGKILL mid-run also spends an attempt.
  The sweep is isolated per claim (`_reclaim_stale_claim`, each in its own `try`/commit/rollback, logged on failure): the loop used to share one commit and sit before `_enqueue_retries` in `tick()`, so one claim whose reclaim raised aborted the sweep and skipped retries for every tenant, every tick.
  A failed claim is simply retried next tick.
- **Graceful stop** (review L-03): the worker's `ShutdownFlag` (SIGTERM/SIGINT) is passed to `RunExecutor(shutdown=)`, which checks it between extract records (a per-record flag read, like the lost-claim check — they ran only when a batch filled, so a source that trickles rows kept a stopping or revoked run going) and once more before `MERGING`.
  A stop there **hands the run back** (`_hand_back`): one fenced `UPDATE … WHERE claim_token=:mine` to `QUEUED` (clearing `claim_token`/`worker_id`, **no attempt spent** — nothing failed) plus the claim delete, in one commit; the half-loaded staging is recreated by the next run's `prepare_staging_table`.
  A merge already under way is left to finish — compose gives the worker `stop_grace_period: 2m` for that (Docker's default is 10s).
  Verified `uv run` (the image's PID 1) forwards SIGTERM.
  A source that blocks without yielding (e.g. a CDC drain waiting on its marker) is not interrupted until it yields.
  An idle worker's poll sleep is sliced (`worker/signals.sleep_unless_stopping`, 1 s) so SIGTERM ends it promptly: one `time.sleep(poll_interval)` resumes after the handler returns (PEP 475).
  The scheduler's wait between ticks was still one `time.sleep` until 2026-11-16 (found in the codebase audit); both loops now share that function.
- **A run uses one pipeline config** (review L-04): `execute()` replaces the loaded `Pipeline` with a column-for-column copy that is **not in the session**, so the commits of `_set_run` can't expire it and reload a newer config.
  The API's "no behaviour edit while a run is active" 409 is an unlocked check-then-commit, so an edit can still commit mid-run; before this the run re-read `read_strategy`/`delete_strategy` after each commit and could stage under FULL_LOAD and apply as CDC.
  Don't read pipeline config through the session inside `execute()`.
- **Destination staging lock:** `PostgresDestination.prepare_staging_table` takes a session-level `pg_try_advisory_lock` keyed on `<schema>.<staging_table>` before touching staging and holds it until `close()`.
  `close()` releases it explicitly (`pg_advisory_unlock_all()`, best effort, logged on failure): a session lock is otherwise dropped only when the server backend exits, asynchronously, so a run starting right after one closed could still find it held (a flaky `test_second_run_cannot_touch_staging_held_by_a_live_run`).
  Staging is per pipeline, so this is what stops a second run of the same pipeline from dropping a live run's half-loaded staging table (which the merge would then treat as the full snapshot — HARD_DELETE deleted live rows).
  Failing to get the lock is a plain `RuntimeError` → `FAILED` (retryable), raised before anything is dropped.
  `cleanup_stale_staging_tables` uses the same lock as its in-use test: it drops a stale-looking staging table only if it can take that table's lock (the active-pipeline list is read before the tables are listed, so a run claimed in between used to lose its fresh staging table — review M-27), under a 5s `lock_timeout`, and rolls its connection back on failure.
  The executor runs both cleanups (staging, slots) through `_housekeep`: a cleanup failure is logged, never the run's failure.
  **A successful run drops its own staging table** right after `SUCCEEDED` is committed (`destination.drop_staging_table`, through `_housekeep`): nothing reads it once the apply has committed, and a retry re-extracts into a new one.
  It used to stay until another pipeline's run in the same schema cleaned it up, so a pipeline alone in its schema kept a second full copy of its last load there for good (1.4 GB beside a 1.5 GB table at 5M rows).
  A FAILED, CONFIG_ERROR, cancelled or handed-back run leaves it for the next run or the stale-staging cleanup.
  `PostgresDestination.drop_staging_table` sets `lock_timeout = '5s'` like that cleanup, so a session reading the table fails the drop instead of hanging the worker (pipeline delete uses the same method, where a failure was already a warning).
- **Pipeline status transitions are explicit** (`api/pipelines.py:_TRANSITIONS`, review L-08): pause/resume only from ACTIVE or PAUSED, enable only from DISABLED or ACTIVE, disable from anything; anything else is 409.
  DISABLED is a hard stop (no schedule, no manual runs) that only `enable` lifts — `pause` on a disabled pipeline used to set PAUSED, which allows manual runs.
  The worker enforces it too: a run claimed for a DISABLED pipeline (queued before the disable) ends `CANCELLED` ("The pipeline was disabled before this run started.") before connecting to anything, instead of executing and recreating the tables a delete just dropped; a PAUSED pipeline's run still executes, as pause stops only the schedule.
- **Pipeline delete closes the door first** (`api/pipelines.py:delete_pipeline`, review M-17): it sets the pipeline DISABLED and commits *before* any destination I/O (the scheduler, retries and Run now all refuse non-ACTIVE, so nothing new can be queued), checks for active runs, drops the final table (fatal on failure) and staging table (warning), then **re-checks** for a run that started meanwhile before deleting rows.
  Any abort restores the original status.
  The last checks (still DISABLED, no active run) run in `_lock_and_recheck` under `SELECT … FOR UPDATE` on the pipeline row, in the same transaction as `_delete_rows`, whose commit releases it; `set_status` and `trigger_run` take the same lock, so an `enable` or Run now arriving after that point waits and then gets a 404, where the checks used to run before `dest.close()` in a transaction of their own and left a window to reopen a pipeline about to be deleted.
  The restore covers a failure in the final delete too, and uses the id read at the start (an error handler must not touch an instance another request may have deleted).
  SQLite ignores `FOR UPDATE`, so the blocking itself is proved against Postgres (`tests/connectors/test_pipeline_delete_lock.py`); the API tests pin the order of checks and that `set_status` asks for the lock.
  Before this a run started mid-delete recreated the table the user had just dropped.
- **One scheduler serves every tenant**, so it must not trust or die on per-pipeline data: the API validates `schedule_config` per `schedule_type` on create and update (`api/pipelines.py:_check_schedule_config`; strict positive ints ≤ 366 days, unknown keys rejected, MANUAL must be empty; omitted keys fall back to `scheduler/evaluator.py`'s defaults), and `SchedulerService` isolates each pipeline (`_enqueue_if_due` in try/except → log + rollback) and each tick (review H-07).
- **Bounded polling** (review M-26): the worker's claim poll is served by the partial index `ix_pipeline_runs_queued` on `queued_at WHERE status = 'QUEUED'` (migration `0010`), and `SchedulerService._enqueue_retries` walks the ACTIVE pipelines and checks each one's latest run (`_latest_run`, indexed) instead of loading every FAILED run in history each tick — so per-tick work scales with pipelines, not with how long the system has run (`test_retry_scan_does_not_grow_with_run_history`).
  Each pipeline costs one indexed latest-run query per pass and nothing else: whether a run is active is read off that run (at most one is active — the unique index — and it is always the newest), where a separate `COUNT` used to double the cost (`test_the_scheduled_pass_costs_one_query_per_pipeline_plus_the_list`).
  A single window query over all runs would be fewer statements but would scan every run in history each tick, so the per-pipeline lookup stays; each pass also lists the active pipelines afresh (a constant, and the sweep between the passes can change what they should see).
- **Retries own a failed pipeline until they run out** (review L-01): while the latest run is FAILED with `attempt <= max_retries`, `_enqueue_if_due` leaves the pipeline to `_enqueue_retries` (backoff `retry_delay_seconds * 2**(attempt-1)`), counted from the failed run's `completed_at` (else `queued_at`), not from when a scheduler notices — `now + delay` made the slot differ between schedulers and added their lag to the backoff, against the L-02 rule; a slot already in the past is simply due; the normal schedule resumes with `attempt=1` once retries are exhausted.
  The scheduled pass runs first in a tick and used to pre-empt every retry.
- Scheduler dedup: partial unique index on `(pipeline_id, scheduled_for WHERE scheduled_for IS NOT NULL)`.
  Use `IntegrityError` + rollback in `_try_insert_run`, but only a *unique violation* (`_is_unique_violation`: pgcode 23505 / SQLite "UNIQUE constraint failed") is the expected lost race; any other `IntegrityError` (FK, NOT NULL) is re-raised to the per-pipeline handler — it used to be swallowed, leaving the pipeline silently unscheduled.
  It only works because `next_run_time` derives the slot from state every scheduler sees alike — never from `now` (review L-02): a first run is slotted at `pipeline.created_at` (`first_run_at`), a breached SLA keeps its computed time, and FIXED_INTERVAL anchors on the last run's `completed_at`, else its `queued_at`.
  With `now` the index never matched, so a scheduler that read "no runs yet" after another's run had already finished queued a second one (the one-active-run index can't see a finished run).
  A slot must never repeat an earlier run's, or that insert is refused on every tick.
- `Pipeline.active_run_id` — column exists, clear-sites exist, but nothing sets it in v1.
  **One active run per pipeline is enforced by the database**: partial unique index `uix_pipeline_runs_one_active` on `pipeline_runs(pipeline_id) WHERE status IN (active)` (migration `0008`; declared with both `postgresql_where` and `sqlite_where` so SQLite tests get the same partial semantics).
  The API's and scheduler's "no active run" checks only give the friendly answer — they raced each other and queued two runs (review H-11); the loser of the insert now gets `IntegrityError` → API 409 / scheduler skip.
  It also makes multiple scheduler instances safe from double-queuing.
  Migration `0008` cancelled surplus QUEUED duplicates (the first writer of `CANCELLED`).

**Two-phase execution:** QUEUED → CLAIMED → RUNNING → STAGED → MERGING → SUCCEEDED.
Terminal: SUCCEEDED, FAILED, CANCELLED, **CONFIG_ERROR**.
The worker writes all extracted records to a staging table before applying — never delete from final table during extraction phase.
For snapshot strategies the apply step is `destination.merge_to_final`; for `CDC` it is `destination.apply_changes` (the executor branches on `read_strategy`).

**Terminal status is the claim's release:** the executor deletes its claim **only after** a terminal status (SUCCEEDED/FAILED/CONFIG_ERROR) is committed.
`_finish` retries that write (`_FINISH_ATTEMPTS`, rolling back between tries so `pool_pre_ping` hands out a fresh connection); if it still can't be written the claim is left in place, the stopped heartbeat lets it go stale, and the sweep re-queues the run.
Failures while closing the connectors or releasing the claim after a run are logged at warning (they were `pass`), and `ClaimHeartbeat.stop()` joins its thread with a timeout (`_STOP_TIMEOUT_SECONDS`, then logs and abandons the daemon thread) so a beat hung on the control-plane connection can't keep the executor in its `finally`.
`BatchWorker.run` and `SchedulerService.run` catch, log and roll back per iteration, so no single run or pipeline can end either process.
Before this a failed FAILED-commit deleted the claim anyway and re-raised, leaving the run RUNNING forever (blocking the pipeline's schedule, Run now, edits and delete) and killing the worker (review H-08).

**Failure classification (executor):** raise `PipelineConfigError` (from `dataroute/errors.py`) for any pre-flight misconfiguration → run ends `CONFIG_ERROR` (**terminal, never retried** — the scheduler only retries `FAILED`).
Any other exception → `FAILED` (retryable up to `max_retries`).
Config checks (capability validation, `cursor_column` presence) must run **before** `connect()` so a bad pipeline fails without opening connections or creating staging tables.
The exceptions are the checks that inherently need the live source, all in **`validation.validate_source_stream`**: the empty-schema check, the **INCREMENTAL cursor column existing in `discover()`'s columns** (a typo'd cursor used to run a silent full load on every run and report SUCCEEDED — review M-06), `validate_source_primary_key`, and for CDC **`BaseSource.cdc_prerequisite_problems()`** (default `[]`; `PostgresSource` reports `wal_level` ≠ logical, `output_plugin_libraries` without wal2json, a user without REPLICATION — before this a missing setting failed every run and was retried).
They run after `discover()` but still before any staging table is created or data written.
The same function backs the wizard's pre-flight: `POST /pipelines/validate` with a `stream` (and `read_config`) connects to the source and runs it, so "Pre-flight passed" means what the first run would check (UX review UX-05 — it used to check only the strategy matrix, and passed a non-unique key that then ended CONFIG_ERROR).
A source it can't reach is reported as `Could not check the source: …`.
The pre-flight request is latest-wins like the other fetches whose inputs can change: after Back, a change and Next, a slower answer for the old configuration can't replace the new one's.
`prepare_staging_table` raises `PipelineConfigError` too, against the live destination: a source column named like a curated column (`_extracted_at`/`_deleted_at`), an incompatible/narrowing type change, and existing NULLs blocking a `SET NOT NULL` — so those are also post-connect `CONFIG_ERROR`s.
The API applies the same `read_config` rule on create as on update (`_check_read_config`: INCREMENTAL needs `cursor_column`) and rejects an empty `stream`.

**Delivery semantics:** at-least-once.
The destination commits on its own psycopg2 connection, separate from the control-plane session, so a crash between the destination commit and the `SUCCEEDED` commit causes a retry that re-applies. all write modes are idempotent on the primary key (MERGE/CDC upsert; APPEND/REPLACE skip existing keys via `ON CONFLICT DO NOTHING`), so a retry never produces duplicate rows.
(This is row-dedup idempotency, not transactional exactly-once — a crash can still re-apply a batch, but the PK dedup makes that harmless.)

**Strategy × write-mode × delete-strategy matrix (enforced in `validate_capabilities`):** these combinations are invalid because they assume a complete snapshot that a partial read can't provide — adding a new combo means checking this:
- `write_mode == REPLACE` requires `read_strategy == FULL_LOAD` (REPLACE truncates then loads the staged set).
- `delete_strategy == HARD_DELETE` requires `FULL_LOAD` (snapshot delete-detection: delete rows absent from staging) or `CDC` (explicit delete events). **Never `INCREMENTAL`** — it would delete every unchanged row.
- `delete_strategy == SOFT_DELETE` requires `FULL_LOAD` **and** `write_mode == MERGE`.
  Rows absent from the snapshot are marked with the curated `_deleted_at timestamptz` on the final table (NULL = live) rather than deleted, and a key that reappears has the marker cleared by the MERGE `DO UPDATE`.
  The marking `UPDATE` carries a `_deleted_at IS NULL` guard so re-runs don't bump an existing marker.
  `INCREMENTAL` is excluded for the same reason as HARD_DELETE; `REPLACE` would truncate the marker history away and `APPEND`'s `DO NOTHING` could never clear a returning row's marker; `CDC` is not implemented (`apply_changes` still raises, and the matrix makes it unreachable).
  **Downstream consumers must filter `WHERE _deleted_at IS NULL`**, and nothing purges soft-deleted rows.
  Because a delete strategy now constrains a write mode, `catalog.py` publishes a fourth constraint kind, `delete_strategy_requires_write_mode`.
- `read_strategy == CDC` requires `write_mode == MERGE`.
- **Empty-snapshot guard** (review M-20): when `merge_to_final` stages **zero** rows and the mode would remove rows (HARD_DELETE, SOFT_DELETE or REPLACE) while the final table still has live rows, it raises before touching anything → `FAILED`.
  An empty snapshot is far likelier a source problem (a revoked grant, an RLS policy, a transiently empty view) than a genuinely emptied table; retries hit the same guard, so a source that really was emptied needs the user to clear the destination table.
  Not covered: a CDC re-snapshot (`full_snapshot`) that comes back empty, since its staging mixes snapshot and streamed rows.

**Records:** `records.py` holds the `Record` dataclass only (`stream`, `data`, `extracted_at`, `operation`).
There is no row hashing — dedup is by the business primary key in SQL (`ON CONFLICT` + `DISTINCT ON`).
`record_key`/`content_hash` were removed when the destination moved to PK-based upsert; don't reintroduce per-row hashing (it crashed on `bytea`/array values and nothing read it).

**Type hints:** Use `X | None` not `Optional[X]`. Use `uuid.UUID | None` not `Optional[uuid.UUID]`.

**Comments:** Write no comments unless explaining a non-obvious invariant. No docstrings.

## A failed cleanup rolls back only itself (2026-10-29)

- **What happened:** issue #123, from the 2026-10-28 review, reproduced by `test_a_failing_cleanup_keeps_the_columns_no_longer_in_the_source`. The run's `columns_not_in_source` update is pending until the RUNNING commit, and `_housekeep` runs between the two. A failed cleanup called `session.rollback()`, which discarded the update: the pipeline kept a stale list, and every later run recorded the same `no_longer_in_source` change again, for as long as the cleanup kept failing (a schema shared with another role's tables).
- **The fix:** `_housekeep` runs each cleanup inside `session.begin_nested()`, so a failure rolls back only the cleanup's own session work (the pipeline-id query) and leaves the run's pending writes. Reordering the calls was rejected: any later write placed before a cleanup would bring the bug back.

## A queued retry is replaced, and a pause cancels it (2026-11-02)

- **What happened:** issues #126 and #127, from the 2026-10-28 review.
  - The scheduler's retry pass inserts a retry at once, QUEUED with `scheduled_for` at the end of its backoff, and a worker claims it only once due. QUEUED is an active status, so until then delete, a behavior edit, "Restart from…", Run now and a connection move all answered "run in progress": up to minutes at the defaults, exponentially more with later attempts.
  - A pause changed only the pipeline's status. The worker claims a paused pipeline's runs, so that manual runs work, and the queued retry or capped continuation ran anyway.
- **The decision (#127, 2026-11-02):** a pause cancels every run the scheduler queued that no worker has claimed (`scheduled_for` set); a manual run (`scheduled_for` NULL) still runs.
- **The fix:** `api/queued.cancel_queued`, in the caller's transaction:
  - a pause cancels them all;
  - delete, a behavior edit, a restart, a connection move and Run now cancel only those not yet due, which is what they replace, then make their usual "run in progress" check. A due run can be claimed at any moment, so it still blocks.
  - The update is guarded on QUEUED, so a run claimed meanwhile is left alone and the caller's check refuses. Each canceled run goes through `alerts.record_run_finished`, like every writer of a terminal status.
- **A run queued just after the pause** (Copilot's review of #170): a scheduler that read the pipeline as ACTIVE before the pause committed can still insert a run after it, which the pause's cancel never saw. The worker cancels a run the scheduler queued for a paused pipeline when it claims one, as it does any run of a disabled pipeline. Locking the scheduler's insert would have closed the same window at a cost on every tick.
- **Lock order** (Copilot's review of #170): every caller locks the pipeline row before canceling its runs. Delete first canceled the retry before its destination work and locked the pipeline only in its last step, the reverse order; a restart meanwhile deadlocked with it, and an aborted delete restored a pipeline whose table it may have dropped. Its early check now passes over a waiting retry (`_assert_no_active_run(waiting_allowed=True)`), and the cancel happens in `_lock_and_recheck`, under the pipeline's lock (`tests/connectors/test_queued_locks.py`). There it cancels every run the scheduler queued, due or not (Copilot's next review): a retry the early check passed as waiting can fall due during the destination work, and refusing then restored a pipeline whose table may already be dropped. The pipeline is DISABLED by then, so a worker would cancel such a run anyway.
- **After a cancel:** the latest run is the canceled one, so the scheduler's retry rule no longer applies and the pipeline follows its schedule again.
- **Not done:** `api/runs.cancel_run` still writes CANCELED without `record_run_finished` (#135, item 1).


## One pass over the pipelines per tick (2026-11-04)

- **Was:** `tick()` ran the scheduled pass, the stale-claim sweep, then the retry pass. Both passes loaded every ACTIVE pipeline and its latest run, two of each per tick, against the rule of one latest-run query per pipeline (#135, item 2). Each asked `upcoming_run` and threw away the plans of the other's kind.
- **Now:** the sweep, then one pass (`_enqueue_due_runs`) that acts on whatever `upcoming_run` returns: a retry is inserted at once with its backoff as `scheduled_for`, as before; a scheduled run or a capped read's next part only once due. The sweep moved first so that the pass reads each latest run as the sweep left it: a reclaimed run is QUEUED again, or FAILED with no retry left (`reclaim_run`), and the pipeline's schedule then takes over in the same tick, not the next. `test_a_tick_reads_each_pipelines_latest_run_once` holds a tick of six pipelines to eight statements; it was fifteen.

## The rest of the engine drift in #135 (2026-11-04)

- **`cancel_run` records its finish:** the "Not done" item of the #127 entry above. It calls `alerts.record_run_finished` in its transaction, and the rule's list of writers names it. No alert fires on a cancel today, so nothing was lost.
- **The runs list's retry state** (`api/runs._following_runs`): the run after each failed run with retries left came from its own query, up to 200 per page; one query now finds them all (a correlated subquery, which SQLite and Postgres both run), and one more loads them.
- **`pipelines.active_run_id`:** the executor's `finally` and `reclaim_run` cleared a column nothing sets. The writes are gone; the column stays, since dropping it needs a migration for nothing.
- **Kept:** `ReadStrategy.CHANGE_TRACKING`, declared and in the strategy matrix's contract with no connector behind it (item 5). The user plans SQL Server change tracking, so it stays; its matrix rows are placeholders until that is built.

## The empty-snapshot guard covers a change read's snapshot (2026-11-06)

- **Was:** the guard above lived only in `merge_to_final`. A CDC or CHANGE_TRACKING run that re-read the table whole (a first run, a restart, a lost position) and found no rows removed every destination row under HARD_DELETE, and marked every one under SOFT_DELETE (#192 added that). The CLAUDE.md rule said any mode that removes rows was guarded. Found while building #192.
- **Now:** `apply_changes` with `full_snapshot` under HARD_DELETE or SOFT_DELETE refuses before touching anything, with the same message, when the stage holds no snapshot row and the table has live rows (under SOFT_DELETE, rows not already marked). A snapshot row is any but a DELETE or a TRUNCATE: deletes after an empty snapshot are still an empty snapshot. The first run of an empty source writes to an empty table and passes; so does a soft-deleted table whose every row is marked already. Postgres, SQL Server and Delta alike, each through `_refuse_an_empty_snapshot`, which `merge_to_final`'s guard now shares.
- **Cost:** a source table that really was emptied while a CDC slot or change-tracking position was lost needs the user to clear the destination, as under FULL_LOAD. A TRUNCATE the change stream carries is a change, not a snapshot, and still empties (or marks) the table.

## A run that ended is never rewritten by its own executor (2026-11-11)

- **Found in** the project review (#247), reproduced with a fake destination: `_set_run` was fenced on the claim token only, and the token is still the run's after SUCCEEDED commits. The lines after that commit sat inside the same `try`, and one of them can raise: a Prometheus counter refuses a negative amount, which is what a driver reports for "count unknown" (`-1`). The handler then recorded FAILED over SUCCEEDED. The data was merged and the checkpoint saved, but the run showed FAILED, was retried (each retry merging again and failing the same way), and ended in a `run_failed` alert for a pipeline whose data was current.
- **Which destination returns a negative count** was not established: SQL Server's `cur.rowcount` and Delta's `updated - marked` are the candidates, neither seen doing it. The same rewrite followed a SUCCEEDED commit whose acknowledgement was lost.
- **Now** `_set_run` also requires an active status, as `expire`, `reclaim_run`, `cancel_run` and `cancel_queued` already did, so a terminal run is never rewritten; and counting the rows can only log.
- **Review of #343 (Copilot):** the first version wrapped all the counts in one `try`, so an unknown `inserted` (-1) raised out of the loop and the run's known `updated` and `deleted` went uncounted. A negative count is now left out by itself, as `None` is. Its third review: the run itself was still stored with `records_inserted = -1`, which the API's totals (`_stats`) then subtracted, so 100 known inserts and one such run showed 99. A negative count is made `None` before SUCCEEDED is written, and the metrics count from the same values.
- **A lost acknowledgement** now leaves the run SUCCEEDED and its claim in place (the executor can't tell the commit landed), for the sweep to remove.

## A panic in a connector fails the run, not the worker (2026-11-11)

- **Found in** the project review (#248), reproduced with a `BaseException` subclass: the executor and the worker loop both caught `Exception`. PyO3 raises a Rust panic as `pyo3_runtime.PanicException`, which derives from `BaseException`, and the rules already note that delta-rs "nests its runtime and panics". Such an exception wrote no status, left the claim, and ended the worker process. The run sat active for the stale threshold, was re-queued as an attempt, and did the same to the next worker: with three retries, four worker crashes ten minutes apart, ending "The worker stopped responding", with the real error only in a dead worker's log.
- **Now** the executor records FAILED with the traceback for any `BaseException` but `KeyboardInterrupt` and `SystemExit`, which still pass through as a request to stop the process.
- **Not made to happen:** a real delta-rs panic. The test raises a `BaseException` subclass from the destination's merge.
- **The worker loop's own `except Exception` is unchanged:** everything a run raises is now handled inside `execute()`.

## The SLA check's latest success has its own index (2026-11-11)

- **Found in** the project review (#254): `_check_one_sla` selects a pipeline's newest SUCCEEDED run once a minute for every SLA pipeline. The only index it could use was `(pipeline_id, queued_at)`, read newest first until a success turned up. For a pipeline that has been failing, or never succeeded, that is every run it has, and it gets worse exactly when a pipeline is broken. The same shape was fixed before for the latest checkpoint (`ix_pipeline_runs_checkpoint`).
- **Measured** on PostgreSQL 16 with 200,000 failed runs of one pipeline and none successful: 17,828 buffers and 88 ms before; 3 buffers and 0.04 ms with a partial index on `(pipeline_id, queued_at) WHERE status = 'SUCCEEDED'`.
- **Migration `0035`** adds it as `ix_pipeline_runs_succeeded`. It is built with a plain `CREATE INDEX`, which blocks writes to `pipeline_runs` while it builds: on a large run history that is seconds to minutes during which no run can be queued or finish. Not measured on a large table here. `CREATE INDEX CONCURRENTLY` would avoid it but can't run inside the migration's transaction; left as it is, like `0017`'s indexes.

## The stale-claim sweep waits after the scheduler was blind (2026-11-11)

- **Found in** the project review (#249), by trace, not reproduced against a real outage. With the control-plane database unreachable for longer than the stale threshold (a major-version upgrade, a long failover), a worker in a long destination merge is unaffected, and its heartbeat fails quietly. When the database returns the scheduler ticks within its interval and the sweep ran first; the worker's next beat is up to a heartbeat away. Every claim was older than the cutoff, so every such run was reclaimed: an attempt spent, the token cleared, the live merge's SUCCEEDED write then lost and its checkpoint with it, and the re-queued attempt failing on the staging lock the first still held. With no retries, FAILED and an alert for a worker that never stopped.
- **Now** the scheduler sweeps only after it has reached the database for half the stale threshold without a failed tick. A failed tick starts that wait again, and so does a restart of the scheduler, which may itself have happened during the outage. A heartbeat is at most half the threshold (`Settings`), so every live worker beats once in the wait and its claim is fresh when the sweep looks.
- **The cost:** a worker that really died is reclaimed up to half a threshold later after a scheduler restart or a failed tick: five minutes on the defaults, on top of the ten the threshold already takes.
- **Review of #343 (Copilot):** the wait was counted from the start of a tick, before any query had succeeded, and only an exception restarted it: a tick blocked on the database for longer than the grace, then answered, let the next tick sweep. It is counted from a tick that finished, and a gap between good ticks longer than the grace restarts it.
- **Its second review:** that gap was measured from the end of the last good tick against the grace alone. Two faults. With ticks spaced wider than the grace (a 60-second interval, a 60-second threshold: grace 30, all accepted by `Settings`) every healthy tick was a "long gap", the wait began again each time, and no stale claim was ever reclaimed. And a tick that itself sat blocked for longer than the grace, raising nothing, kept the wait it had already served. The gap is now measured from when the last good tick began, against the interval plus the grace.
- **What the scheduler still can't see:** an outage that begins and ends inside one of its sleeps. With the default 10-second interval that is too short to make a live claim stale; with an interval as long as the grace it is not. Keep `FERRYMAN_SCHEDULER_INTERVAL_SECONDS` well under the heartbeat.
- **Only what the scheduler can see.** A tick that fails for another reason than the database starts the wait too; the scheduler doesn't tell them apart, and waiting is the safe side.

## A run that lost its claim has its blocked call canceled (2026-11-11)

- **Found in** the project review (#250), by trace. A user cancels a run two hours into a merge. `cancel_run` clears the token; the next heartbeat matches no row, sets `lost` and its thread ends. Nothing canceled the connectors' calls, and the executor reads `lost` only between extracted records, so the merge ran to its end and committed on the destination for a run nobody owned, while the worker claimed nothing else. And since the heartbeat thread was what kept `/livez` fresh during `execute()`, the probe went stale after the stale threshold and an orchestrator would restart the worker mid-merge. The same held for a run the sweep reclaimed. The earlier note calling cancel "best effort" predates connectors having `cancel()`.
- **Now** the heartbeat that finds the claim gone calls the same `_cancel_calls` the time limit uses (`on_lost`). The blocked call raises in the run's thread; the executor sees `lost`, records nothing (whoever took the claim already did) and counts the run as `claim_lost`, not `failed`.
- **What it interrupts** is what `cancel()` can: a Postgres or SQL Server statement, which rolls back an unfinished merge. A Delta merge or rewrite under way can't be interrupted and still commits; a CDC read has its own bound. The guide's sentence on canceling says so.
- **Up to a heartbeat late,** as the time limit is.
- **Not verified:** how an orchestrator's probe settings turned the stale `/livez` into a restart. The tests use a fake destination whose `cancel()` releases a blocked merge.

## A run is stamped by the database's clock (2026-11-11)

- **Found in** the project review (#251), reproduced with a 30-second skew. "The latest run" (`_latest_run`, `_load_checkpoint`) is ordered by `queued_at`, and each process stamped it from its own clock: the scheduler for scheduled runs and retries, the API for Run now. With the API host ahead by more than a short run's lifetime, a Run now that failed fast was followed by a retry the scheduler stamped earlier. The retry succeeded, but the failed manual run stayed "latest", so `upcoming_run` planned the same retry slot on every tick and the unique index refused it each time, silently. A `FIXED_INTERVAL` pipeline was never scheduled again until someone queued a later run, and the newer run's checkpoint was passed over too.
- **Now** both stamp `queued_at` with `database_now(session)`: `clock_timestamp()` on Postgres, the wall clock and not the transaction's start, since a scheduler's transaction can be older than a run the API queued meanwhile. One clock orders every run. On SQLite, in the tests, it is the process's clock: one process, and no clock there finer than a second.
- **Not the model's default.** Dropping the Python-side default and leaving the column's `server_default` would do the same on Postgres, but SQLite's `CURRENT_TIMESTAMP` has whole seconds, and thousands of tests order runs made in one.
- **Review of #343 (Copilot):** `pipelines.moved_at` was still the API host's clock, and `since_move` compares it with `queued_at`. With the database's clock ahead of the API's, a run queued before a connection move could count as queued since, and its checkpoint from the old place be read. `moved_at` is stamped by `database_now` too. Not tested under skew: it is the same call the run's stamp uses, and the move's tests run on SQLite, where both are the process's clock.
- **A slot refused three ticks running is logged** (`_REFUSALS_BEFORE_WARNING`), once: losing a slot to another scheduler happens one time, and the same slot refused again and again means the pipeline isn't being scheduled, whatever the cause.
- **With NTP the skew should not occur;** how common it is in real deployments is unknown.

## Checking a place is free takes a lock on its database (2026-11-12)

- **Found in** the project review (#267), by trace. "Two pipelines never write one table" was checked by reading the pipelines on every connection that reaches the database, under a lock on only the request's own connections. Two creates through two destination connections to one database, reading through two different sources, each read the table as free before the other committed, and both were saved; nothing at run time refuses it, and a `REPLACE` or `HARD_DELETE` pipeline then removes the other's rows. A connection edit that moves a pipeline onto a database makes the same check and had the same gap against a create there.
- **Narrower than the issue said:** two creates reading through one source connection already waited on that row, so only creates with different sources, or a create beside a move, were open.
- **Now** `places.lock_database` takes `pg_advisory_xact_lock` on a key hashed from the organization and the database as `same_database` matches it (`validation.database_of`), before `_assert_target_free` in create and before `_check_new_places`'s check in a connection edit that moves a destination. The second request waits, then reads the first one's pipeline and is refused (409). `same_database` reads the other connections afresh (`populate_existing`), since one may have moved while it waited.
- **Not the other connections' row locks,** which the issue suggested first: each request holds its own connection's row by then, so two taking each other's deadlock, and an edit would hold up every create on the database for as long as it runs. This is the control plane's first advisory lock; the connectors' staging locks are the session kind, on the destination.
- **Verified** on PostgreSQL 16 (`tests/connectors/test_pipeline_create_lock.py`): each test fails without its lock call. On SQLite, under the API tests, it is a no-op.
- **Still open:** two connections whose settings don't match (an address and a name for it) are two databases to this lock as to the check, as the guide's limits say.

## A SQL Server cancel and a cursor's close crashed the process (2026-11-20)

- **What happened:** the source contract's cancel case (#434, PR #442) crashed the `azure-sql` CI job with a segmentation fault inside `AzureSqlSource.cancel`. The heartbeat's thread calls pyodbc's `Cursor.cancel`, which is `SQLCancel` with the GIL released. That wakes the run's thread, whose statement it canceled, and the run's thread closes the cursor at once, freeing the statement handle `SQLCancel` was still using. A worker cancelling a run past its time limit, or one whose claim was gone, could crash the same way and take every run on the worker with it.
- **Measured:** the case passed 15 times in a row locally, so the race is rare there. A loop that does nothing else (one thread runs a 20 ms statement and closes its cursor; the other cancels it in a tight loop) crashed with exit 139 on every one of three tries without a guard, and ran about 800 rounds without a crash on every one of three tries with it.
- **Decision:** every statement of the SQL Server source and destination runs on a `sqlserver.GuardedCursor`, whose `close` and `cancel` hold the connector's lock, which `close()` takes before closing the connection too. A cancel on a cursor already closed does nothing. That loop is now a test (`test_sqlserver.py`, in a process of its own, so a crash fails the test rather than ending the run), which fails without the lock.
- **Not a fix:** waiting longer before the cancel, or catching the error: the crash is in native code, and nothing in Python sees it.

## A SQL Server cancel can still crash in unixODBC, and the guard's test cancels once (2026-11-21)

- **What happened:** the guard's own test (`test_a_cancel_and_a_close_from_two_threads_never_overlap`) crashed the `azure-sql` job once with a segmentation fault, on the release pull request #458, and passed when run again (#459). Nothing had changed `connectors/sqlserver.py` since the guard.
- **Cause:** not the guard's overlap. unixODBC's `SQLCancel` clears the statement's diagnostic records (`function_entry`) before it takes any lock, and takes none below threading level 3. pyodbc's `execute` reads those records (`SQLGetDiagRecW`) when its statement fails, which a canceled one does, so one thread walks a list the other is freeing. The guard can't cover it: the read is inside `execute`, which a cancel has to be able to interrupt. The overlap #459 suspected, `SQLCancel` with `execute`'s own `SQLFreeStmt`, is not where it crashed.
- **Measured** (2026-11-21, the amd64 worker image under emulation on an arm64 Mac, pyodbc 5.5.0, msodbcsql18 18.7.1.1, unixODBC 2.3.11, four runs of two minutes each unless said):
  - the test's loop as it was, canceling the latest cursor in a tight loop: a crash in 8 of 8 runs, the four timed ones within 3 to 13 seconds. All four native stacks read were a null dereference inside `SQLGetDiagRecW`, called from pyodbc's `GetErrorFromHandle` on the run's thread;
  - the same loop on the arm64 image: about 790,000 rounds without a crash;
  - the same loop on amd64 with unixODBC built from upstream's master (`fb4a3222`): 292,877 rounds without a crash;
  - each cursor canceled once: 23,779 rounds and 17,676 cancels without a crash;
  - each cursor canceled once, without the guard's lock: a crash in 4 of 4 runs within 2 to 6 seconds, inside the driver's `SQLCancel`, which is #442's crash; and in 10 of 10 runs of the test's own five seconds.
- **Upstream:** fixed in unixODBC by `ea454e4996` (2026-10-17, "Protect diagnostic lists with a lock at every threading level"), in no release yet: the newest is 2.3.14, and the images install Debian's 2.3.11. Master was tested whole, not that commit alone.
- **Decision** (maintainer, 2026-11-21): the images keep the distribution's unixODBC, and the test cancels each cursor once, which is how a worker cancels: the heartbeat calls `on_lost` once and returns. It still fails without the lock. The tight loop is gone because it failed for a fault Ferryman can't fix; it is also what found that fault.
- **Still open:** a worker's one cancel can land while the run's thread reads a statement's error, and crash the worker with every run on it. Not seen in 17,676 cancels, and not zero. It closes when the images carry a unixODBC with the fix. Never cancel a cursor in a loop until then.
- **Not chosen:** building unixODBC from the upstream commit in the worker and API images, which puts unreleased C code under every SQL Server statement and a from-source build in both Dockerfiles for a crash that costs retried runs, not data. Canceling with `KILL` from a second connection was not tried: it is believed to need a server permission a source's read-only user lacks, which was not checked.


## A connection limits how many runs use it at once (2026-11-22)

- **The gap** (#465): total concurrency was the number of workers, each taking the oldest due QUEUED run, and nothing limited runs per connection. The several-tables wizard (#426, 0.33.0) made 200 first runs on one source a single click: every worker loading from one server, and every run queued after the burst behind it. Read from the code, not measured.
- **Decided with the maintainer,** each as recommended:
  - the limit lives on the connection (`max_concurrent_runs`, NULL for none), with no `FERRYMAN_*` default, which would change existing deployments on upgrade;
  - per connection, not per database: per database needs settings compared across connections on every poll;
  - both sides: one count per connection of the runs that read or write through it;
  - enforced in the claim's transaction: a transaction advisory lock per limited connection, then the count, then the guarded `UPDATE`;
  - the candidate query itself leaves out runs whose connection is full, so ten held-back runs never hide one that could start;
  - a waiting run counts as late for the SLA: the alert is about the data's age, and the operator set the limit;
  - first runs do not yield to scheduled ones in this change.
- **Why the lock, not a slots table or the connection rows.** A slots table lets a constraint enforce it, as `uix_pipeline_runs_one_active` does, but every path that ends or requeues a run would have to free the slot (five terminal writers, the graceful stop, the reclaim), and a missed one leaks capacity for good. A count of the held statuses needs none of that: every such path already leaves them. Locking the connection rows would make every claim wait on a connection edit and the reverse.
- **The count is exact.** A claim sets CLAIMED under the lock and the count includes CLAIMED, under READ COMMITTED, which nothing in the control plane changes. A worker that died holding a run is counted until the stale sweep requeues it, which is right: it may still be connected.
- **What the race test had to be.** Eight workers calling `_try_claim_next_run` at once against a limit of 2 claimed exactly 2 with the lock removed: they walk one list of candidates, meet on its first row and go one at a time by that row's lock alone. The lock matters when their lists differ (one worker's clock is behind, so a retry is due for another and not for it; a run handed back mid-poll). The test therefore gives each worker its own run through `_attempt_claim`: without the lock 3 were claimed of a limit of 2, and with the locks taken unsorted Postgres reported a deadlock between two runs needing the same two connections. `tests/connectors/test_claim_limit.py`; SQLite takes no lock, so the control-plane suite covers the count only.
- **Accepted: a run needing two limited connections can be passed over.** It is a candidate only at a poll that finds room on both. While it waits for one, newer runs needing only the other may take that one's places. Oldest-first takes it first whenever both have room, and a finishing run frees a place on both its connections at once, so the usual shape (every run through one source and one warehouse) does not starve. The alternative, strict queue order per limited connection, was turned down by the maintainer: a place would stand idle while the run ahead waited on its other connection, and every poll would rank the waiting runs of each limited connection. The guide says so.
- **Calls from the design's builder check, confirmed by the maintainer:**
  - `ferryman_oldest_queued_run_age_seconds` leaves out a held-back run: it is defined as the oldest run a worker could claim, and its alert reads "workers falling behind";
  - `waiting_on` names the connection only for a caller holding `pipelines:view`: `runs:view` does not imply it (#138), and a run's answer named no place before;
  - `waiting_on` is on `RunOut` only (the runs lists, `GET /runs/{id}`, Run now's answer), not on `LastRunOut`, so the Pipelines list, a pipeline's summary, the Catalog and Data flow show such a run as queued;
  - the catalog's description of QUEUED says a run may be waiting for room under a limit.
- **Costs.** A claim of a run with no limited connection adds one small query (`limited`) and no lock. The candidate query tests each due QUEUED run it passes until it has ten that may start, against the index of held runs (`ix_pipeline_runs_held`, a handful of rows), so a poll during a burst of 200 held-back runs tests about that many. A runs page asks one more query when it holds a due QUEUED run, and a second when a connection there has a limit; the design said none without a limit, but that first query is how it learns there is none.
- **Not done:** a deployment-wide default, a limit per server, staggering, a metric of held-back runs, and `waiting_on` on the pipeline summaries.
- **Not verified:** the limit on a large source under a real burst; the app's new field and lines were tested and built, not looked at in a browser.
