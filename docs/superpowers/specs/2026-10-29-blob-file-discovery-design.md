# Blob Storage file discovery: the change feed, then storage events

An `INCREMENTAL` pipeline over a folder of files finds its new files by listing the whole folder
on every run. Storage lists by name, at most 5,000 names a request, with no filter on
modification time, so a run lists every file to find the few that changed. On a folder of
464,963 files that cost about 4.5 minutes per run, the same for a run that read 15,000 files as
for one that read 200,000, and the same again for a scheduled run with nothing new to read.

This adds two other ways to find a folder's new files, after Databricks Auto Loader, which
offers directory listing and file notifications:

1. **The change feed** (this change): the storage account's own log of changes to its blobs.
2. **Storage events** (a later change): Event Grid delivers `BlobCreated` events to a Storage
   queue, which DataRoute reads, as Auto Loader's file notification mode does.

Listing stays the default. It is right for a small folder, and it is how every mode starts and
recovers.

Settled with the user:
- **Change feed first,** storage events next, each in its own pull request.
- **Storage events use a queue and subscription the operator creates,** from scripts DataRoute
  ships, like Auto Loader's "provided" queue. DataRoute only reads the queue. Its credential
  needs no rights on the management plane.
- **The feature reproduces Auto Loader's discovery, nothing more:** no local emulator. Tests use
  fakes of the change feed and the queue, as the Blob Storage tests already do.
- **A deleted file's rows stay in the destination,** as they do today. Both mechanisms report
  deletes, and applying them can be a later option.

## The setting

`file_discovery`, a read option of a folder of files (not a Delta table, which has its own log):

| Value | Finds the files changed since the last run by |
|---|---|
| `listing` (default) | listing the whole folder, as today |
| `change_feed` | reading the storage account's change feed |
| `events` (later) | reading the Storage queue its Event Grid subscription fills |

It applies to `INCREMENTAL` reads. A `FULL_LOAD` reads every file, so it always lists, and the
field says so.

**It can change on an existing pipeline.** Read options are fixed once a pipeline exists,
because they decide its columns (a file format, CSV settings). This one doesn't, and an existing
pipeline must be able to turn it on without being made again, since a new pipeline reads every
file again. A `read_schema` property marked `x-editable: true` is one that doesn't decide the
columns:
- the API lets it change on update (`_kept_namespace` keeps only the others fixed);
- the edit form shows it as a control, not as fixed text;
- the wizard doesn't read the columns again when it changes.

Changing it is a behavior edit: refused while a run is in progress, and it needs use of both
connections, like a change of strategy.

## The change feed

### What Azure gives

From Microsoft's documentation ("Change feed support in Azure Blob Storage"):
- One feed per storage account, in its `$blobchangefeed` container, for every container in the
  account. It is off until it is turned on (portal: Data protection → Enable blob change feed).
  It isn't available on an account with a hierarchical namespace.
- `meta/segments.json` holds `lastConsumable`: a segment dated after it must not be read.
- The feed is cut into hourly segments, `idx/segments/YYYY/MM/DD/hhmm/meta.json`, each naming
  its `chunkFilePaths`. Each chunk is a folder of Avro files, `00000.avro` and on.
- A record has `eventType` (`BlobCreated`, `BlobDeleted`, …), `subject`
  (`/blobServices/default/containers/<container>/blobs/<name>`), `eventTime`, and `data` with the
  blob's `etag` and `contentLength`.
- Records are ordered per blob only. "The time represented by the segment is approximate with
  bounds of 15 minutes", so to have every record of a time, read the hour before and the hour
  after.
- Records appear "within a few minutes" of the change, but a segment can be read only once
  `lastConsumable` reaches it, which lags behind the present by an hour or more.
- Logs are kept for as long as the account's retention says, forever by default.

### A run's files

A change-feed run reads exactly the files a listing would. Only how it finds the candidates
differs:

1. **The window.** The feed is read from `from − 2 hours` to `lastConsumable`, where `from` is
   held in the run's position (below). The 2 hours cover the hour before a record's time and
   the 15-minute bounds.
2. **The candidates.** Every `BlobCreated` record whose subject is under the pipeline's
   container and folder, filtered as the listing's files are: the format's extensions, File
   names containing, hidden names, the files of a Delta table below the folder. The names are
   deduplicated.
3. **Their properties.** A `HEAD` (Get Blob Properties) of each candidate, fetched concurrently
   like the files themselves, gives its current Last-Modified, size and ETag, exactly as a
   listing gives them. A candidate since deleted (404) is dropped. A file rewritten after its
   record has its new time, and its later record says so too.
4. **The cut-off.** Only files modified before `min(Storage's time − 60 s, lastConsumable − 30
   minutes)` are taken; the rest wait for a later run. The first term is today's settle window.
   The second: a file modified at T has its record in a segment dated at most T + 15 minutes, so
   T ≤ lastConsumable − 15 minutes guarantees its record was read, and 15 minutes more is margin.
   Without it, a file at 10:05 whose record was read could move the watermark past a file at
   10:02 whose segment wasn't consumable yet, which would then never be read.
5. **The read** is today's: files modified after the watermark (strictly after, as now), in
   (modified, name) order, capped by Rows per run and resumed by position as now, fetched
   concurrently.

So a run never reads a file a listing wouldn't, and the watermark, the settle window, capped
runs, Restart from… and the dedup on the key all keep their meaning.

**The latency is the feed's:** a file is read once `lastConsumable` is 30 minutes past it,
usually 1.5 to 2.5 hours after it lands (from the documented segment lag, not measured). A
pipeline that needs files sooner wants storage events.

### The position

The checkpoint of a change-feed run carries, beside its watermark,
`"discovery": {"from": <time>, "columns": {<name>: <type>}}`:
- **`from`**: before it, every file was either read or already at or below the watermark. It is
  the cut-off of a run that read to its end, or the time of the last file read by a capped run
  that stopped at its cap, since the rest of its pass lies after that file. It never moves back
  except to that file.
- **`columns`**: the folder's columns as of that run, which the next `discover` needs (below).

The executor passes the position back to the source before `discover` (the `discovery_position`
attribute, set on the instance as `read_options` and `cloud_token` are), and stores what the
source returns from `discovery_checkpoint()`. It is generic, and None for every other source.

**No position means a listing**, as a CDC run without a position re-snapshots:
- the first run;
- a run after Restart from… (from the beginning or from a run): the position goes with the
  checkpoint it replaces;
- a run whose cursor column changed;
- a run that must refill a rebuilt column, which reads every file;
- a run after `file_discovery` was turned on.

A listing run in change-feed mode records a position too: `from` is its own cut-off (the
listing's time − 60 s). So turning the feed on costs one more listing, and runs read the feed
from then on.

**Falling back to a listing** when the feed can't cover the window:
- the earliest segment in the feed (other than the empty `1601/01/01` marker) is dated after
  `from − 2 hours`. Either retention has removed what the window needs, or the feed was turned
  on after `from`. For the first two hours or so after the feed is turned on, runs keep listing.
- The run says which it did, in the log.

### Columns without a listing

`discover` takes a folder's columns from its 20 newest files. Finding those takes a listing, the
very thing to avoid. In change-feed mode with a position:
- **`discover` samples the newest of the window's files** (up to 20).
- **It widens the position's `columns` with them** (a column a new file adds, a type that
  widens), as the listing's sampling widens the 20 files' columns.
- **A column that no longer appears stays,** where a listing's sampling would let it go. The
  destination keeps every column anyway, and it fills again from any file that has it.
- **A file read that doesn't fit the columns** is the same `CONFIG_ERROR`, naming the file.

The window's listing (the candidates and their properties) is made once, by `discover`, and the
read takes it, as a listing's is today.

### Checked before a run

When `file_discovery` is `change_feed`, `discover` reads `meta/segments.json`:
- **No `$blobchangefeed` container:** `CONFIG_ERROR`, "the storage account's change feed is off:
  turn it on (Data protection → Enable blob change feed)". So the wizard's schema request, the
  pre-flight and every run say so.
- **Refused (403):** the run fails and is retried, as any refusal is, and the message says the
  sign-in needs read access to `$blobchangefeed`.
- **A `file_format` is required** with the change feed. Choosing the format most files have
  takes a listing.

### Access

The feed is account-wide, in its own container:
- **A SAS** needs read and list on `$blobchangefeed` as well as on the data container: an
  account SAS (Blob service; container and object resource types; read and list), not a SAS for
  one container.
- **A cloud credential** needs Storage Blob Data Reader on the account, or on both containers.

`cloud_needs` and the connection form say so.

### Not in this change

- Reading the feed's chunks concurrently: a window is two or three hours of the account's
  changes.
- A periodic full listing as a safety net. The change feed is a durable, ordered log, which
  storage events are not. Storage events need one, and get one (below).
- Deleted files, as settled.

## Storage events (the next change)

Auto Loader's file notification mode on Azure is an Event Grid subscription on the storage
account that delivers `Microsoft.Storage.BlobCreated` events for the folder (a subject filter)
to a Storage queue, which Auto Loader reads.

- **Setup, by the operator:** a queue and a subscription, from an `az` script and a Bicep
  template that DataRoute ships, with the subject filter for the container and folder. One queue
  per pipeline.
- **The setting:** `file_discovery: events` with the queue's name (`notification_queue`), both
  read options. The queue is on the same account (`<account>.queue.core.windows.net`), signed in
  the same way:
  - a SAS with the Queue service, read and process;
  - or Storage Queue Data Message Processor for a cloud credential.
  - `cloud.sign_in_problem` and the endpoint guard take the account's queue host as they take
    its blob host.
- **Events are recorded before they are consumed.** A queue message is invisible to everyone
  else while one reader has it, and gone once deleted. Each run therefore first moves the
  queue's messages into a control-plane table (a migration, per pipeline: blob name, event time,
  received), and deletes each message only after its row is committed. The run then reads the
  table's pending files, like the change feed's candidates. Its SUCCEEDED marks them consumed in
  the same transaction. A failed run leaves them pending for its retry. The database is the
  record, as everywhere else in DataRoute.
- **No watermark filter:** events arrive unordered, sometimes late, so a pending file is read
  whatever its time. The dedup on the key absorbs a file read twice.
- **A full listing every `listing_interval`** (a read option, 24 hours by default), as Auto
  Loader's `backfillInterval`, because Databricks notes that the clouds don't guarantee every
  event under rare conditions.
- **No position, no Restart from a run:** a consumed event is gone. Restart from the beginning
  lists the folder.

## Tests

- **A fake change feed** in the Blob Storage tests' `FakeStorage`: `$blobchangefeed` with
  `meta/segments.json`, segment manifests and Avro chunks written with fastavro, and `HEAD`. The
  tests cover:
  - finding new files without listing the folder;
  - the cut-off on both terms;
  - the window from the position;
  - records of other containers and folders, hidden names, other formats and Delta tables below
    the folder, all left out;
  - a deleted candidate;
  - a rewritten file;
  - falling back to a listing (no position; the feed not reaching back);
  - the feed off, refused, and no format;
  - a capped pass whose `from` is its last file;
  - columns remembered and widened.
- **The executor:** the position round-trips through the checkpoint, and goes with a restart, a
  new cursor column and a refill.
- **The API:** an `x-editable` option changes on update; any other is still refused.
- **The SPA:** the edit form offers the editable option and sends it; the wizard keeps the key
  and cursor when it changes.
