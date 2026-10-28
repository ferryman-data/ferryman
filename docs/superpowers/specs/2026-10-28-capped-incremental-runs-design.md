# Capped incremental runs

An `INCREMENTAL` pipeline can cap the rows one run reads (`max_rows_per_run`). A run that reaches
the cap merges what it read, like any run, and the scheduler queues the next one at once,
which carries on from where the last one stopped. The runs repeat until one reads fewer rows
than the cap. A connection lost at 80% of a 100M-row backfill then costs one chunk, not the
whole backfill.

Asked for, and settled with the user:
- **Merge each chunk** into the final table as it lands, not once at the end.
- **`INCREMENTAL` only.** `FULL_LOAD`'s `REPLACE`, `HARD_DELETE` and `SOFT_DELETE` need the
  whole snapshot. A `CDC` snapshot has to line up with its replication slot.
- **A row count,** not a time limit, for now.

## Behavior

- **The setting:** `max_rows_per_run` on the pipeline, unset by default (no cap), at least 1. It
  is refused on any read strategy but `INCREMENTAL`, and on a source that can't stop a read at a
  row count. Today that means a Delta table in Blob Storage.
- **Every run is capped,** not only the first. Catching up after a long outage is the same
  problem.
- **A capped run:**
  1. Reads in the order the source declares (below), from where the last run stopped, or from
     its watermark if the last run finished.
  2. Stops at the cap.
  3. Merges and succeeds as any run does, with the watermark of what it read.
  4. When it stopped at the cap, its checkpoint also holds where it stopped (`resume`). The
     pipeline counts the rows of the pass so far (`backfill`), committed with the run's
     SUCCEEDED.
- **The next run is queued at once** (`upcoming_run`'s `continue` kind), whatever the schedule,
  `MANUAL` included, while the pipeline is ACTIVE and no restart is pending. A paused pipeline waits. A failed chunk is
  retried as any run is, from the last chunk that succeeded.
- **A run that reads fewer rows than the cap ends the pass.** Its checkpoint is a plain
  watermark, the pipeline's `backfill` is cleared, and the schedule takes over again. A source
  with exactly a multiple of the cap left ends with one empty run.

## Order

A capped read is in **cursor, then primary key** order on every run, including a first run with
no watermark. NULL cursors sit where the database's ascending index puts them: last on PostgreSQL
(`NULLS FIRST` can't use a plain ascending index), first on SQL Server.

Key order alone would lose rows. A row updated after its chunk was read takes a new cursor
value, which can be below the cursor of a row a later chunk reads. The pass's final watermark
would then be past it, and it would never be read again. In cursor order, a row updated after
being read moves ahead of the position and is read by a later chunk.

The position is the last row's `(cursor, key)`, and the next run reads strictly after it. The
key is unique, so ties at the cap are impossible and no row is read twice or skipped. Inside the
NULL cursors the position is the key alone. On SQL Server, past them the read carries on at the
pass's watermark (`cursor_value`, unchanged while the pass is in the NULLs).

| Source | Order | Stops | Position |
|---|---|---|---|
| PostgreSQL | `ORDER BY c NULLS LAST, k…` with `LIMIT` the cap | exactly at the cap | `{"cursor": c, "key": [k…]}` of the last row |
| SQL Server | the same, `TOP (?)`, in pages when an index orders the table by the cursor then the key, else one query | exactly at the cap | the page bookmark (`_bookmark_expr`: exact `datetime2` text) |
| Blob Storage files | files by `(modified, name)`, as already listed | after the file that reaches the cap, so a run goes past it by at most one file | `{"cursor": modified, "key": [name]}` of the last file |

The source receives `row_limit`, the pipeline's `key_columns` and `resume` in its state, and
returns `resume_position()`. `resume_position()` is None when it read to the end, else the raw
values, which the executor serializes as it does watermarks (`_serialize_cursor`).

## Checkpoint

```json
{"cursor_column": "updated_at", "cursor_value": "2026-03-01T10:00:00+00:00",
 "resume": {"cursor": "2026-03-01T10:00:00+00:00", "key": [48213]}, "key_columns": ["id"]}
```

- **`cursor_value`** is the watermark of everything read so far: the last row's cursor, or the
  pass's watermark while it is in the NULLs. A run that drops the cap, or a restart, can fall
  back to it; it re-reads from there and skips nothing.
- **`resume` is used only when it still applies:** the same cursor column and the same
  `key_columns`, a cap still set, and no restart pending. Otherwise the run reads from
  `cursor_value`.
- **Restart from the beginning or from a past run** starts a new pass from that point, and
  resets the pipeline's `backfill` count.

## Not capped

- **A refill read.** A run that must fill a rebuilt column (`executor._full_read`) reads in
  full, uncapped: its destination clears the refill marker after the merge that filled every
  row. A rebuild of a large table is rare; capping it would need a refill pass that spans runs.
- **A Delta table in Blob Storage:** delta-rs scans it unordered. Ordering it would mean sorting
  the rest of the table for every chunk. It is refused when the pipeline is saved, and when a
  run finds the folder is a Delta table.

## Cost

- **With an index on `(cursor, key)`,** or on the cursor of a table clustered on its key, each
  chunk is a seek on Postgres and SQL Server.
- **Without one,** each chunk scans and sorts the rows past the position. A 100M-row backfill in
  1M-row chunks then reads the table about 50 times in all. The guide says to add the index, and
  the SQL Server source logs a warning, as it does today.

## API and UI

- **`max_rows_per_run`** on create, update (like `run_timeout_seconds`, not a behavior change)
  and every pipeline response.
- **`backfill: {"rows": n, "since": "<iso>"}`** on a pipeline mid-pass, else null.
- **`next_run.kind`** is `continue` for the queued next chunk.
- **The wizard's Behavior step and the edit form:** "Rows per run", under the cursor column,
  shown only for `INCREMENTAL`. On the Behavior step, not the Schedule step, so the pre-flight
  check that runs on entering Schedule & review checks it.
- **The pipeline page:** "Backfilling: 37,000,000 rows so far, since …", and next run "Next part
  of the backfill, due now".
- **Metrics:** `dataroute_runs_enqueued{kind="continue"}`.

## Migration

`0030`: `pipelines.max_rows_per_run` (integer, null) and `pipelines.backfill` (JSON, null as
SQL NULL).
