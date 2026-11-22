# A canceled run keeps its place under a limit until its worker lets go

Issue #478. Follows #465 (the limit on runs at once per connection) and the known limit #477 documented.

## Intent

A connection's limit counts the runs workers hold. A run that is canceled, or expired at its time limit, leaves that count the moment its status is written, while its worker is only asked to stop at its next heartbeat and lets go of the database some time later. A run taken in its place overlaps it: one for each run canceled, for a time the heartbeat does not bound.

For a limit set to bound load that hardly matters. For one set because the server caps its sessions, the replacement can be refused a connection: the thing the limit was set to prevent. The run should keep its place until its worker has let go.

## Goals

- A held run that is canceled or expired still counts against its connections' limits until its worker has closed its connectors.
- A worker that never reports back (it died, or its call never returns) cannot hold a place for good.
- No change to fencing: how a run's writes are guarded, and how a heartbeat learns its claim is gone, stay as they are.
- A deployment with no limits pays nothing on a claim, as today.

## Non-goals

- The other endings (succeeded, failed, handed back, canceled by the executor itself for a disabled pipeline). Each is written by the run's own thread, which closes its connectors straight after; the gap is the time a `close()` takes.
- A run reclaimed by the stale sweep: its worker has been silent for the stale threshold already.
- Making a cancel stop a call it cannot interrupt (a PostgreSQL CDC drain, a Delta commit under way).
- A hard guarantee past the bound below.

## Today (read 2026-11-22)

- `api/runs.cancel_run`: one `UPDATE` from any active status to CANCELED, clearing `claim_token` and `worker_id`; deletes the claim; `record_run_finished`.
- `worker/heartbeat.ClaimHeartbeat.expire`: the same shape, to FAILED, fenced on the token, and the heartbeat then cancels the connectors' calls (`on_timeout`). A canceled run's heartbeat finds its claim gone on its next beat and does the same (`on_lost`).
- `worker/executor.RunExecutor.execute` ends every run in one `finally`: it stops the heartbeat, closes the source and the destination, then releases the claim if it recorded the ending itself. A run canceled or expired arrives there as `claim_lost` or `timed_out`.
- `run_limits.held` and `may_start` count runs in `HELD_RUN_STATUSES`.
- `_CDC_DRAIN_TIMEOUT` is 900 seconds; `FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS` defaults to 600 and is read by workers and the scheduler, not the API.

## Approaches

1. **A deadline on the run's own row (chosen).** The two writers stamp the run with when its place is given up at the latest; the worker clears the stamp once its connectors are closed; the count includes a run whose stamp is still ahead of the clock. Nothing to free on any other path, and a stamp nobody clears runs out by itself.
2. **An occupancy table**, freed on teardown with stale recovery (Copilot's proposal on #472). Turned down in #465's design: every path that ends a run must free its row, and a missed one leaks a place for good.
3. **Keep the claim row until teardown** and count claims. The heartbeat learns a cancel by finding its claim gone; this would need another signal, under every run's fencing.
4. **Leave it documented** (#477). The limit then cannot be relied on by an operator whose server caps sessions.

## Design

### The column

`pipeline_runs.releasing_until`: nullable timestamp with time zone. NULL on every run except one that was canceled or expired while a worker held it and whose worker has not yet let go. Beside it `releasing_token`: the claim that was ended (the row's `claim_token` as the ending found it), so that only that claim's execution gives the place up. Migration `0040`, with a partial index on `pipeline_id` where it is not NULL (a handful of rows: the count reads it on every claim poll).

### Who sets it

Both in the `UPDATE` that already writes the ending, so there is no moment between the two:

- `cancel_run`: `releasing_until` is now plus the bound, and `releasing_token` the row's claim token, when the row's status is one of `HELD_RUN_STATUSES`, else NULL (`CASE`s on the row as it was: a QUEUED run holds nothing). The process's clock, as `completed_at` in the same statement.
- `ClaimHeartbeat.expire`: the same. An expired run is always held.

### Who clears it

The execution whose claim was ended, and no other: `UPDATE … SET releasing_until = NULL, releasing_token = NULL WHERE id = :run AND releasing_token = :its own claim's token` (`run_limits.let_go`). The worker hands the executor the token it claimed with, since a canceled row no longer has it.

- **At teardown:** in `RunExecutor.execute`'s `finally`, after the source and the destination are closed, whenever this thread did not record the run's ending itself (`not finished`), whatever the outcome is called: a cancel followed by a connector's error ends as `failed`, and one landing as the worker stops as `handed_back`. Only when both `close()` calls returned: one that raised may have left a session open, and the hold is then left to its deadline.
- **Before anything is opened:** an execution that finds its row's token gone (canceled between the claim and here) gives the place up at once.
- **Never another claim's:** an execution whose row holds a different token than the one its worker claimed with opens nothing and clears nothing. A run taken back by the sweep and claimed again is the second claim's.

A failure to write the clear is logged and left to the deadline, as a claim that can't be released is left to the sweep. A run reclaimed or truly handed back was never stamped, and the statement matches nothing.

### What keeps the row

A run still holding is not purged by retention, and its pipeline can't be deleted (409, "still stopping") in the delete's early check and its locked one: deleting the row would drop the hold, and that worker may still be writing the table a delete drops. Nothing else waits for it: setting a restart leaves the row alone.

### What counts

A run is held when its status is in `HELD_RUN_STATUSES`, or `releasing_until` is later than now. One predicate in `run_limits`, used by `held`, `may_start` and through them the claim, the scheduler's queue-age gauge and `waiting_on`. "Now" is passed in as the worker passes it for `scheduled_for` today.

### The bound

`FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS` from the moment of the cancel or expiry: the time after which Ferryman already treats a silent worker as gone. The API now reads it (for `cancel_run`), so it joins the settings set on more than one service; `docs/site/configuration.md`, `deployment.md` and both compose files say so.

Accepted: a call still running past the bound overlaps the run that takes its place. With the defaults that is a CDC drain between 600 and 900 seconds after a cancel. The guide keeps a shortened form of today's known limit for it.

### What changes for a user

- After a cancel, the next run on a full connection starts when the canceled one's worker has let go, usually within a heartbeat, not at once.
- A timed-out run's retry on a connection at its limit waits the same way. Today it is free "at once".
- `waiting_on` reads as it does: the connection is at its limit. It does not say a place is being given up.
- A pipeline with no limited connection is unchanged: one run per pipeline is still the index's rule, and a stamped run is terminal, so its pipeline's next run is not held up by it.

## Tests

- **`run_limits` (SQLite):** a terminal run with `releasing_until` ahead counts and holds a queued run back; one behind, or NULL, does not; it counts once for a pipeline using one connection twice.
- **`cancel_run` (API):** canceling a RUNNING run stamps it with now plus the threshold; canceling a QUEUED run stamps nothing; the answer and the audit event are unchanged.
- **`expire` (worker):** stamps the run it fails.
- **Executor:** a run canceled mid-write clears its stamp after both connectors are closed; one expired does too; a close that raised leaves it; another claim's stamp is left; a cancel followed by a connector's error, and one landing as the worker stops, both clear it; a run canceled before it started clears it at once with its own token and not with another; an execution whose row holds another token opens nothing; a failure to clear is logged and raises nothing; a run that ends by itself writes no such `UPDATE`.
- **Delete, retention, restart:** a delete waits for a holding run and goes through once it is cleared or run out; retention keeps one; a restart is set regardless.
- **Worker claim:** with a limit of 1, a canceled run's place is not taken until the stamp is cleared, and is taken once it is, or once the bound has passed.
- **Real Postgres:** the claim's lock and count with a releasing run in the count.
- **Migration:** `test_migrations.py` matches the model.

## Confirmed with the maintainer (2026-11-22), and as built

The bound is the setting, never a number in the code. The gaps in the first cut that Copilot's reviews of #480 found (the claim's token, a failed close, a cancel before the start, after a failure and during a stop, the delete and retention, the restart) are in the sections above and in `docs/decisions/engine-execution.md`.

## Put to the maintainer before the build

1. **The bound:** the stale-claim threshold (above), so no new setting, at the cost of the API reading it. The alternative is a fixed bound in code.
2. **A retry now waits** for its timed-out run's worker on a limited connection. I think that is right; it is the visible change.
3. **`waiting_on` says nothing new.** Naming a place "being given up" is a later nicety.

## Left to the builder

- The predicate's exact SQL and the index, provided an unlimited deployment adds nothing to a claim.
- Whether the clear is its own method on the executor or part of the claim's release.
