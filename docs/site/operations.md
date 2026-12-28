# Operating notes

What to know when you run Ferryman in production: how it shuts down, how limits and held connections behave, what it deletes, and how to rotate its secret key.

## Shutdown

Give workers a stop grace period of at least two minutes. When a worker receives `SIGTERM`, what it does with a run depends on how far the run has got:

- If the run is still extracting, the worker hands it back to the queue. This doesn't spend a retry.
- If a merge is already under way, the worker lets it finish.

## Runs at once

A connection's **Runs at once** limit is enforced when a worker takes a run. The worker counts the runs that workers hold through the connection, and takes the run only if the count is under the limit, so the limit holds however many workers you run.

A run whose worker crashed still counts until the scheduler hands the run back, which happens after `FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS`.

Among the runs that may start, the oldest starts first. Ferryman doesn't stagger a burst of first runs, and it doesn't put scheduled runs ahead of them.

### Limits, SLAs and metrics

- A run that waits on a limit is still late for its pipeline's SLA, because the alert is about the age of the data and you chose the limit. A limit that is too low for the pipelines on a connection therefore shows up as SLA alerts, not as an error.
- `ferryman_oldest_queued_run_age_seconds` leaves out a run that waits on a limit, so "workers falling behind" stays about workers.

### A run that needs two limited connections

A run whose source and destination connections both have a limit starts only when both have room. While the run waits for one connection, newer runs that need only the other connection can take its free places, so the waiting run can be passed over more than once. Whenever both connections have room, the waiting run goes first. If such a run keeps waiting, raise either limit.

### A canceled or timed-out run keeps its place

A run that is canceled, or stopped at its time limit, keeps its place under the limit until its worker has closed its connections.

- This usually happens within a heartbeat.
- It takes longer when the worker is in a call that can't be interrupted, such as a PostgreSQL CDC read or a Delta commit that is under way.

So the next run on a full connection starts only after the worker has let go. That includes the retry of a timed-out run.

If the worker never reports back, or its connection could not be closed, the run holds its place for `FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS` from the cancel. After that, the place is free.

- Set `FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS` on the API too, because the API stamps a cancel with it.
- Set `FERRYMAN_WORKER_HEARTBEAT_SECONDS` on the API as well, because every process checks the two settings against each other.
- You can't delete the pipeline until the place is given up. The response says that the pipeline's last run is still stopping.

## A paused or disabled connection

A paused or disabled connection is held. Ferryman checks a connection's state twice: when the scheduler queues a run and when a worker claims one. The scheduler queues no runs for a pipeline whose source or destination is held, and no worker claims a queued run of such a pipeline.

A run that a worker claimed at the instant a pause committed started before the pause, so it finishes.

### SLAs and metrics while a connection is held

- The time a connection is held is left out of a pipeline's SLA, the same as the pipeline's own pause. The SLA counts from the moment the connection is back.
- Ferryman raises no SLA alert while the connection is held. If an SLA alert is open, Ferryman closes it without sending a recovery message.
- A run that was already going and then fails for good still raises its failure alert.
- `ferryman_oldest_queued_run_age_seconds` leaves a held run out, so "workers falling behind" stays about workers.

### Editing a held connection

You can edit a held connection, and that includes pointing it at another server. What happens to the queued runs that the connection is holding depends on the edit:

- An edit that moves the connection's pipelines (another server, database or schema) cancels those runs, because they would read or write the old place. A move cancels a retry that is waiting out its backoff in the same way.
- A rename, or a change to the connection's limit or its access, cancels nothing.

Deleting a pipeline or changing its behavior cancels that pipeline's held runs in the same way.

## Run time limit

A run's time limit is the pipeline's own, or else `FERRYMAN_RUN_TIMEOUT_SECONDS`. When a run passes its limit, Ferryman records the run as FAILED with "The run exceeded its time limit of …" and retries it like any failure. The run's pipeline is free at once.

- Ferryman cancels the database call that the run was blocked in, on both Postgres and SQL Server. This rolls back an unfinished merge.
- The limit is checked on every heartbeat, so it can fire up to `FERRYMAN_WORKER_HEARTBEAT_SECONDS` late.
- If the cancel can't reach the server (a dead network path), the worker stops reporting progress. Its liveness probe then fails after the stale-claim threshold, so the orchestrator restarts the worker.
- A CDC read is not canceled. It has its own 15-minute bound.

## History retention

The scheduler deletes old runs, alerts and, if you ask for it, audit events.

- It deletes runs older than `FERRYMAN_RUN_RETENTION_DAYS`, and sent alerts of the same age.
- It deletes audit events only if you set `FERRYMAN_AUDIT_RETENTION_DAYS`.
- A job's runs are deleted at the same age as pipeline runs, except each job's latest run.

The scheduler always keeps four kinds of run:

- an active run;
- each pipeline's latest run;
- each pipeline's latest successful run, which its SLA is measured from;
- each pipeline's latest run that holds the incremental watermark or CDC position that the next run resumes from.

When a run is deleted, the changes it made to its destination table stay in its pipeline's schema history. Record totals, run charts and run history cover only the runs that are kept, and show the date they start from.

### How the purge runs

The purge deletes in batches of 1,000 a tick, then runs hourly once it has caught up. It was measured on Postgres at 3 million runs over 1,000 pipelines:

| Measure | Result |
|---|---|
| Time for one batch | about 36 ms (99th percentile 71 ms) |
| Draining a backlog of 2.2 million old runs (retention first switched on over a year of history) | about six hours of ticks, without holding up scheduling |

Postgres doesn't shrink a table after a purge. Autovacuum frees the space for new rows, and only `VACUUM FULL` (which locks the table) gives the space back to the disk.

## Recovering from a bad read

Use **Restart from…** on the pipeline when rows were missed (a cursor that skipped rows, a source fixed after the fact) or when a destination table was damaged. You can restart from two places:

- **From the beginning.** The next run re-reads the whole table. A `CDC` pipeline re-snapshots, and under `HARD_DELETE` it deletes the destination rows that the source no longer has.
- **From a past watermark.** The next run re-reads only the rows past that watermark.

If the restart run fails, Ferryman keeps the restart, so the retry reads from the same place. The restart clears only when a run succeeds. Restarting needs `pipelines:update` and is recorded in the audit log.

Two errors at the source need a fix of their own:

- **A cursor column whose type changed.** The last watermark may no longer be a value of the column, such as text in a column that is now an integer. Every run then stops as a configuration error, "The watermark, text, isn't a value of …". Restart the pipeline from the beginning.
- **A source row that its own query can't read**, such as a row on which a view's cast fails. The run stops as a configuration error that names the table and the condition, never the value. Correct the row or the view at the source.

## Secret key

Keep `FERRYMAN_SECRET_KEY`. Ferryman can't read a secret that was stored under a key the variable no longer lists. Until you enter that secret again, its connection's runs end `CONFIG_ERROR`, and alerts can't be sent to its channel.

## Rotating the secret key

Give every process (API, workers, scheduler) the same value at each step, and finish each deploy before you start the next.

1. Set `FERRYMAN_SECRET_KEY=<old>,<new>` and deploy. Nothing changes yet, but every process can now read the new key, so none fails on a secret written under it during the next rollout.
2. Set `<new>,<old>` and deploy. From now on, new and re-entered secrets are encrypted under the new key.
3. Run `ferryman-rotate-secrets` from the API image, with the same environment. It re-encrypts every stored secret under the first key, in batches. Run it again until it exits 0, which it does only when every secret is under the first key.
4. Run `ferryman-rotate-secrets --check`. It writes nothing and exits 0 when no secret is left under an older key. Then set `<new>` alone and deploy.

`ferryman-rotate-secrets` reports:

- how many secrets it re-encrypted;
- how many were already current;
- how many changed during the run. If someone re-enters a secret while the command runs, the command leaves that secret as they entered it;
- any secret that no key can read, by id and name and never by value.

A secret that no key can read was stored under a key that was lost. The only fix is to enter it again.

## Control-plane connections are bounded

Every process connects to the control-plane database with a 10-second connect timeout, a 30-second `tcp_user_timeout` and TCP keepalives. If the server has gone (a failover, a dropped network path), the connection errors in about 30 seconds instead of blocking for minutes. A long query is not affected.

## Network reach

The API and the workers must reach your source and destination databases. The API connects for **Test**, table lists and pre-flight checks.

Ferryman always refuses link-local addresses. It resolves each connection's host, checks the address, and then connects to the address it checked. A name therefore can't pass the check and then answer the driver's own lookup with another address (DNS rebinding).

If a host name doesn't resolve, Ferryman refuses to connect that time. A run that hits this fails and is retried like any failed run.

## Ferryman's own database server

No connection may read from the server that holds the control plane, and none may write to it unless `FERRYMAN_ALLOW_CONTROL_PLANE_DESTINATION` is set.

Ferryman compares addresses first. Then, on every PostgreSQL connection, it asks the server itself, so the same server behind a pooler, a published port or a second address is refused too. Asking the server takes two things:

- The connection takes a transaction advisory lock (`pg_advisory_xact_lock`) for a moment. Any role may do that unless you revoked it.
- Ferryman opens a short connection to its own database.

A physical replica of the control-plane server, or a server restored from its backup, holds the same users and secrets. Ferryman refuses it as well, wherever the server lets a plain role call `pg_control_system()`.

If Ferryman's own database can't be reached, or doesn't answer within 10 seconds, the connection fails and the run is retried.

If Ferryman's own database is behind a connection pooler in transaction mode, give the pool room for the check. A worker holds one server connection for its run and needs a second for the check.

## CDC and replication slots

Each CDC pipeline holds a replication slot on its source database. The slot retains WAL until runs consume it, so a paused CDC pipeline grows the source's WAL.

Ferryman drops a pipeline's slot, if it can, in two cases:

- when you delete the pipeline;
- when you point the pipeline's connection at another server, which drops the slot on the old server.

If the slot stays, because the source refused the drop or couldn't be reached, the response to the delete or the save tells you and gives the reason. If you remove the last CDC pipeline on a database, check for a leftover `dr_slot_*` slot and drop it with `pg_drop_replication_slot`.

Ferryman drops only the slots of pipelines it made, so two deployments can read one source database without dropping each other's slots. A slot is named `dr_slot_` followed by the pipeline's id without dashes. If that pipeline no longer exists in any deployment that reads the database, the slot is safe to drop.
