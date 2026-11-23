# Connectors

## Sources

| Connector | Read strategies | Notes |
|---|---|---|
| PostgreSQL | `FULL_LOAD`, `INCREMENTAL`, `CDC` | CDC uses logical replication through the `wal2json` plugin, with one replication slot per pipeline. See [CDC prerequisites](#postgres-cdc-prerequisites). Signs in with a password or an Azure or AWS [cloud credential](./cloud-sign-in.md). |
| SQL Server / Azure SQL | `FULL_LOAD`, `INCREMENTAL`, `CHANGE_TRACKING` | `CHANGE_TRACKING` reads SQL Server's change tracking: inserts, updates and deletes, with no CDC agent and no `sysadmin`. A `datetime2`, `datetimeoffset` or `time` keeps all seven of its fractional digits, as far as the destination can hold them (see [when the destination holds less than the source](#when-the-destination-holds-less-than-the-source)). See [SQL Server change tracking prerequisites](#sql-server-change-tracking-prerequisites). SQL authentication over TLS, or an Azure [cloud credential](./cloud-sign-in.md) (Microsoft Entra). Needs the Microsoft ODBC Driver 17 or 18 for SQL Server (the API and worker images include 18). A table with a primary key is read in pages (the connection's "Rows per query", 10,000 by default), so a long read holds no locks while rows are written. An `INCREMENTAL` run past its watermark is paged only when an index orders the table by the cursor then the primary key (an index on the cursor alone does, on a table clustered on its primary key); otherwise it is read in one query. |
| Azure Blob Storage | `FULL_LOAD`, `INCREMENTAL`, `CDC` (Delta tables) | Reads a folder of CSV, Parquet, JSON Lines or JSON files, or a Delta table, from a container. Signs in with a SAS token, an Azure [cloud credential](./cloud-sign-in.md) or anonymously. See [Reading Blob Storage](#reading-blob-storage). |
| Azure Cosmos DB | `FULL_LOAD`, `INCREMENTAL` | Reads a container's documents through the NoSQL API. Signs in with an account key or an Azure [cloud credential](./cloud-sign-in.md). A source only. See [Reading Azure Cosmos DB](#reading-azure-cosmos-db). |

![The Azure Blob Storage connection form](./screenshots/connection-blob.png)

### Reading Blob Storage

**What it reads**

- A folder of CSV, Parquet, JSON Lines or JSON files (`.csv`, `.parquet`, `.jsonl`/`.ndjson` with an object per line, `.json` with one object per file, up to 64 MiB; subfolders included, names starting `_` or `.` skipped), or a Delta table, from a container.
- Each folder is a stream, and `*` is the whole container, its top and every folder (for a dated layout such as `2026/05/04/`).
- A folder above a Delta table reads around it, never the table's files.
- In the wizard, **Folder** takes a path you type (`sales/2026`), or opens a list to walk down: the top's folders first, then the folders of the one you choose, each level asked of Storage only when it opens, so a container of any size lists quickly. Typing while the list is open narrows it to the names starting that way. **Read …** takes the folder you are in, with every folder under it.

**The pipeline's file settings**

- The pipeline, not the connection, picks the file format (prefilled with the one most of the folder's files have; files of other formats are left out), which files by name (**File names containing**, matching case on the file's own name: one pipeline per kind of file when a folder mixes them) and, for CSV, the delimiter (comma, semicolon, tab, pipe or another single character), whether the first row names the columns (else `column_1`, `column_2`, …), the quote character (double, single or none) and the encoding (UTF-8, UTF-16, Latin-1 or Windows-1252).
- They are fixed once the pipeline exists, except **Find new files by** (below).
- Quoting is optional per field, but read strictly: a field that opens with the quote character without being properly quoted (`'90s` under single quotes) fails the run as a configuration error naming the file and line, rather than merging rows.

**Sign-in:** a SAS token (Read and List; an account SAS to read the change feed), an Azure [cloud credential](./cloud-sign-in.md) with Storage Blob Data Reader (its token renewed as a long read goes on), or anonymously for a container whose public access level is Container.

**How a run reads**

- A run lists its folder in up to `FERRYMAN_BLOB_READ_CONCURRENCY` parts at once (8 by default; Storage's List Blobs `startFrom`), and fetches up to that many files at once, each over a kept-open connection, and takes the folder's rows in order, oldest file first.
- A request that can't connect, loses its connection, or meets Storage's busy or server errors (408, 429, 5xx) is tried up to five more times over about 30 seconds, or after Storage's `Retry-After`, while a refusal (403, a missing container) fails at once.
- Every row gets `_file`, `_file_row` and `_file_modified_at`.

**`INCREMENTAL` and finding new files**

- `INCREMENTAL` follows `_file_modified_at` only: it reads the files changed since the last run, a changed file again whole, including the newest files at once. Each run looks back 10 minutes before the newest file read so far and skips the files it already read there, by name and ETag, so a file listed late with an older time, or rewritten under its name, is still read. A late file is read with the files after it in those 10 minutes again, oldest first and by name within one time, so a row both have ends with the newer file's value. A file whose time is more than 10 minutes behind one already read isn't read. After a Restart or a refill, the files in those 10 minutes are read again (rows are matched on the key, so nothing doubles).
- **Find new files by** is how it finds them, and the one file setting an existing pipeline can change:
  - **Listing the folder** (the default) lists the whole folder every run.
  - **The account's change feed** reads the storage account's [blob change feed](https://learn.microsoft.com/azure/storage/blobs/storage-blob-change-feed) for the files created since the last run, then reads those files' current properties, so a run lists nothing and costs what's new, not the folder's size.
- The feed must be on (the account's **Data protection**, **Enable blob change feed**; an account with a hierarchical namespace has none) and the sign-in must read its `$blobchangefeed` container: an account SAS with Read and List on the blob service, or Storage Blob Data Reader on the account or on that container. A run whose feed is off fails as a configuration error saying so, and so does creating the pipeline.
- A file is found an hour or two after it lands, once the feed's published segments are 30 minutes past it.
- The first run, a run after a Restart, a refill, and a run whose last place the feed no longer reaches (its retention, or a feed turned on less than about two hours before) list the folder once instead.
- Only created and rewritten files are found: a file whose metadata or properties alone changed isn't read again, as a listing would.
- A `FULL_LOAD` always lists.

**Columns**

- Setting a pipeline up (the wizard's columns and its check before **Create**) lists only the folder's first 5,000 names, by name: a larger folder's columns come from the 20 newest of those, not of the folder, and the wizard says so; the first run reads the folder's newest and adds any column they have. With **Columns: The whole object** the columns are known, and setting up lists nothing.
- Editing a pipeline that reads the change feed takes the columns its last run saved; one that lists reads them as a run does.
- Columns and types come from the folder's 20 newest files: CSV columns are text with an empty field read as NULL; JSON Lines and JSON types follow the values (numbers exactly, nested values as `jsonb`), or, with **Columns: The whole object**, each object lands whole in one `jsonb` column, `payload`, whatever fields it has (key it by `_file` for `.json`, `_file` and `_file_row` for JSON Lines); Parquet's are its own.
- There is no primary key to take: pick one (`_file`, `_file_row` identifies a row by its place).

**A Delta table**

- A folder with a `_delta_log` is read as the table, never as its Parquet files: its current rows, deletion vectors and column mapping included, its columns and types from the table's schema, and `_delta_version` (the table version read) in place of the file columns. Its partition folders aren't offered.
- `INCREMENTAL` on a Delta table follows a column of the table, as on Postgres: any integer, decimal, float, text, date or timestamp column (such as `updated_at`), read from the last run's highest value on (`>=`, or `>` under `APPEND`), plus the rows where it is NULL. Files whose statistics rule a run's range out aren't opened. It needs a column the table's writers keep up to date, and deletes reach the destination only under `FULL_LOAD` with `HARD_DELETE` or `SOFT_DELETE`.
- `CDC` reads a Delta table's change data feed: the first run reads the table whole and records its version, and each later run reads the changes after that version, deletes included. An update that changes a row's key removes the old key at the destination. See [Delta CDC prerequisites](#delta-cdc-prerequisites).

### Reading Azure Cosmos DB

**What it reads**

- A container of an account's NoSQL API (formerly the SQL API), from `<account>.documents.azure.com`. The connection names the account and, optionally, the database; each container is a stream.
- Cosmos DB for PostgreSQL is read with the PostgreSQL connector. The MongoDB, Cassandra, Gremlin and Table APIs aren't read.
- Every request goes to the account's own host: the client doesn't follow the account's regional endpoints, so a multi-region account is read from its primary one.

**Rows and the key**

- A row is a document: `_partition_key`, `id`, `_ts` (when it last changed, in seconds since 1970), then its properties. Cosmos DB's own `_rid`, `_self`, `_etag` and `_attachments` are left out.
- An `id` is unique only within its logical partition, so the key is `_partition_key` and `id` together, preselected in the wizard. In a container partitioned by `/id`, `id` alone is a key.
- `_partition_key` holds the document's values of the container's partition key paths, as a JSON array: `["eu"]` for `/region`, `["t1",7]` for a hierarchical key `/tenant`, `/user`, and `{}` in place of a path the document doesn't have (`[{}]`). A NUL in a value is kept as `\u0000`, so no two partition keys become one.
- A document with a property named `_partition_key` fails the run as a configuration error; read that container with **Columns: The whole document**.

**Columns** (a pipeline setting, fixed once it exists)

- **One per property** (the default): a column for each top-level property of the container's 1,000 newest documents, typed from their values: numbers exactly (`bigint`, or `numeric` with a fraction), text, `boolean`, and nested objects and arrays as `jsonb`. A run samples again, so a new property becomes a column. A document whose property the sample doesn't have, or whose value doesn't fit its column's type, fails the run as a configuration error naming the document and property.
- **The whole document**: each document lands whole in one `jsonb` column, `payload`, whatever properties it has, beside `_partition_key`, `id` and `_ts`. Nothing is sampled. Choose it for a container whose documents don't share their properties.

**Sign-in:** the account's key (its read-only key is enough), or an Azure [cloud credential](./cloud-sign-in.md) with a Cosmos DB data-plane role (its token renewed as a long read goes on).

**How a run reads**

- `FULL_LOAD` reads every document; deletes reach the destination with `HARD_DELETE`, `SOFT_DELETE` or `REPLACE`.
- `INCREMENTAL` follows `_ts` only: each run reads the documents whose `_ts` is at or past the last run's highest, under every write mode, since `_ts` counts whole seconds and a document can change later in that second. Rows are matched on the key, so the ones read again aren't doubled. Deletes don't reach the destination under `INCREMENTAL`.
- It takes only documents changed at least a minute before the run began, by Cosmos DB's own clock. A query reads the container page by page with no snapshot, so a document changed while a run pages through would otherwise be stamped behind what the run reads and be missed; this way it is the next run's. The newest minute's changes always wait for the next run.
- One query reads the container across its partitions, 1,000 documents a page. Cosmos DB charges request units for it: a `FULL_LOAD` of a large container costs about what reading every document does, so give the container the throughput it needs or schedule the read for a quiet time. The client waits out throttling (429) and retries it.
- A refusal (a wrong key, a role not yet granted, throttling past the client's retries) fails the run and it is retried; a database or container that isn't there is a configuration error.
- No `CDC` (the change feed), and no **Rows per run** cap.

### What a connection's check asks

Before a connection is saved, and when it is tested, each connector is asked what its credentials may do. Nothing is created to find out.

| Connector | As a source | As a destination |
|---|---|---|
| PostgreSQL | usage of the schema; that it may read its tables (`has_schema_privilege`, `has_table_privilege`) | usage of the schema and the right to create tables in it |
| SQL Server, Azure SQL | the right to read the schema's tables, or some columns of one (`HAS_PERMS_BY_NAME`) | `CREATE TABLE` in the database and `ALTER` on the schema, and `SELECT` and `INSERT` on the schema: a table made there belongs to the schema's owner. Without `UPDATE` (a pipeline that merges or soft-deletes, and any pipeline when a column is rebuilt for a changed type) or `DELETE` (one that hard-deletes) the check warns and the save is yours: a pipeline that only appends and ignores deletes needs neither until a column is rebuilt |
| Snowflake | | connecting checks the database and warehouse; what the role may create is not checked |
| Blob Storage | connecting lists the container | writing can't be asked without writing: not checked |
| Cosmos DB | connecting reads the database | |

A failure names the user and what it lacks, with the `GRANT` that gives it. SQL Server shows a user only the tables it holds some right on, so a schema it may read nothing in looks empty to it, and is reported so.

## Destinations

| Connector | Write modes | Delete handling | Notes |
|---|---|---|---|
| PostgreSQL | `APPEND`, `MERGE`, `REPLACE` | `IGNORE`, `HARD_DELETE`, `SOFT_DELETE` | Creates the table if it is missing, adds columns the source gains and widens compatible column types; never drops columns. Can write into a table that already exists. Names are limited to Postgres's 63 bytes, so a longer source table name needs a destination table name of its own, and a source column with a longer name must be left out of the columns copied: the run stops as a configuration error naming it. Signs in with a password or an Azure or AWS [cloud credential](./cloud-sign-in.md). |
| SQL Server / Azure SQL | `APPEND`, `MERGE`, `REPLACE` | `IGNORE`, `HARD_DELETE`, `SOFT_DELETE` | SQL Server 2016 or later, Azure SQL Database or Managed Instance, on a database at compatibility level 130 or later (the default from 2016). Creates the schema and the table if they are missing, adds and widens columns as on PostgreSQL, and can write into a table that already exists. Types follow the source's: `text` and `varchar(n)` become `nvarchar` (`max` past 4,000 characters), `timestamptz` `datetimeoffset`, `uuid` `uniqueidentifier`, `bytea` `varbinary(max)`, `boolean` `bit`, and a `numeric` without precision `decimal(38,18)`; JSON, arrays and types SQL Server has no match for (`interval`, `inet`, enums) are stored as text. A text key column is `nvarchar(450)` with a binary collation, so `abc` and `ABC` are two keys, as at the source. Names may be 128 characters. Needs `db_ddladmin`, `db_datareader` and `db_datawriter` on the database, and the Microsoft ODBC Driver 17 or 18 for SQL Server (the images include 18). Signs in with SQL authentication over TLS or an Azure [cloud credential](./cloud-sign-in.md). See [the limits](./limits.md). |
| Azure Blob Storage | `APPEND`, `MERGE`, `REPLACE` | `IGNORE`, `HARD_DELETE`, `SOFT_DELETE` | Writes a Delta table into a folder of a container (**Folder**, such as `sales/orders`: letters, digits, `.`, `_` and `-`, each folder starting with a letter or digit), which any Delta reader reads, this connector's source included. The container is the connection's, or picked per pipeline; it isn't created. Each run's write is one Delta commit, so a reader sees all of a run or none of it; another writer committing to the table first makes the run fail and be retried. Creates the table in an empty folder (a folder of other files, or one inside another Delta table, is refused) or writes to a Delta table already there. Adds columns the source gains; widening a column's type, or rebuilding one, rewrites the whole table in one commit. Types follow the source's: integers, decimals, floats, booleans, dates and binary as Delta's own; `timestamptz` as `timestamp` (UTC) and `timestamp` as `timestamp_ntz`, which needs a reader supporting Delta's reader version 3; text, `uuid`, `time`, JSON and arrays as strings; a `numeric` without precision as `decimal(38,18)`. Keys compare exactly: `abc`, `ABC` and `abc ` are three keys. Each run stages its rows on the worker's local disk (its temp directory, `TMPDIR`) and removes them when it ends. Signs in with a SAS token (Read, Add, Create, Write and List, and Delete to drop the table with its pipeline) or an Azure [cloud credential](./cloud-sign-in.md) with Storage Blob Data Contributor. `OPTIMIZE` and `VACUUM` are yours to run: every run adds files, and `REPLACE` and rewrites leave the old ones until a vacuum. See [the limits](./limits.md). |
| Snowflake | `APPEND`, `MERGE`, `REPLACE` | `IGNORE`, `HARD_DELETE`, `SOFT_DELETE` | Writes a table into a schema of a database, in upper snake case (`ORDER_ID`, Snowflake's own) or with the source's names, chosen per pipeline. Creates the schema and the table if they are missing, adds columns the source gains and widens a `NUMBER`'s precision; can write into a table that already exists. Signs in with a key pair, as a service user. Each run resumes the connection's warehouse. See [Writing to Snowflake](#writing-to-snowflake) and [the limits](./limits.md). |

### Writing to Snowflake

**The connection**

- **Account** is the account identifier, `orgname-accountname` (Snowsight's account menu copies it). Ferryman connects to `<account>.snowflakecomputing.com`, and each run uploads its rows to the account's internal stage, which is cloud storage of Snowflake's (on AWS, an S3 host such as `sfc-…-customer-stage.s3.<region>.amazonaws.com`): the API and the workers need outbound HTTPS to both.
- It signs in with a key pair only: **User** is a service user (`TYPE = SERVICE`) with the public key set (`ALTER USER … SET RSA_PUBLIC_KEY = '…'`), and **Private key** is its PKCS#8 private key in PEM, with **Private key passphrase** when the key is encrypted. A key pasted without its line breaks still reads. Both are stored encrypted and never shown again.
- **Warehouse** runs the loads, and each run resumes it if it is suspended: its auto-suspend decides what the runs cost. The Catalog, the table lists and the wizard's checks read Snowflake's metadata (`SHOW`, `DESC`), which needs no warehouse.
- **Role** defaults to the user's own. It needs `USAGE` on the warehouse and the database, and `CREATE SCHEMA` on the database for Ferryman to create schemas. A schema it creates is its own; on a schema another role owns, Snowflake's documentation asks for `USAGE`, `CREATE TABLE` and `CREATE STAGE` on it (not tested here), and adding a column to a table that already exists needs that table's `OWNERSHIP`. A database or warehouse the role can't use fails **Test** with a message naming it.
- The session runs in UTC whatever the account's time zone, so a `timestamptz` is stored and compared as one instant.

**Names** (chosen on the wizard's Route step, with the table, and fixed once the pipeline is created)

- **Upper snake case** (the default): `orderId` becomes `ORDER_ID`, `HTTPServer` `HTTP_SERVER`, `first name` `FIRST_NAME`, and a name starting with a digit gains an underscore (`2fa` becomes `_2FA`), so every column can be queried without quotes. The default table name follows it (`orderLines` becomes `ORDER_LINES`); a table name you type is used as typed. Ferryman's own columns are `_EXTRACTED_AT` and, where the pipeline writes them, `_DELETED_AT`, `_RUN_ID` and `_FIRST_SEEN_AT`.
  - Two source columns that become one name (`orderId` and `order_id`) are refused, by pre-flight and by every run, as a configuration error naming both: leave one out of the columns copied.
  - So is a name with no such form: one with a character outside ASCII (`prénom`), since an unquoted Snowflake name is ASCII, or one of nothing but separators. Choose **As in the source**, or leave the column out.
- **As in the source:** every name exactly as the source has it, quoted (`"orderId"`), and `_extracted_at` and `_deleted_at`, as they are named on the other destinations.
- Names may be 255 characters.

**Types**

| The source's | Snowflake's |
|---|---|
| `smallint`, `integer`, `bigint` | `NUMBER(38,0)` |
| `numeric(p,s)` | `NUMBER(p,s)`, at most 38 digits with at most 37 after the point; a negative scale (`numeric(5,-2)`) `NUMBER(7,0)`; with no declared precision `NUMBER(38,18)` (see [when the destination holds less than the source](#when-the-destination-holds-less-than-the-source)) |
| `real`, `double precision` | `FLOAT`, NaN and the infinities included |
| `boolean` | `BOOLEAN` |
| text of any length, `char`, enums, `interval`, `time with time zone` and anything else | `VARCHAR`, with no length |
| `uuid` | `VARCHAR(36)` |
| `date` | `DATE` |
| `timestamp` | `TIMESTAMP_NTZ(9)` |
| `timestamptz` | `TIMESTAMP_TZ(9)`, in UTC |
| `time` | `TIME(9)` |
| `json`, `jsonb`, arrays | `VARIANT`, each number written without an exponent, which Snowflake would store as a double |
| `bytea` | `BINARY` |

Every time keeps nine fractional digits, so none is cut (SQL Server's seven included). Keys compare exactly: `abc`, `ABC` and `abc ` are three keys. The table's primary key is declared, as Snowflake declares every key, without being enforced: Ferryman's merge is what keeps one row per key, and another writer can still add a second. A table whose declared key isn't the pipeline's (one made outside Ferryman, or after the pipeline's key changed) is checked once for two rows with one value of the key: with any, the run stops as a configuration error saying how many; without, the pipeline's key becomes the declared one, and the change is listed when it replaced another. Columns are nullable but for the key's and `_EXTRACTED_AT`: a NOT NULL left by an earlier key, or made by hand, is dropped.

**How a run writes**

- Each run stages its rows in a temporary table and a temporary stage of its own session, then merges them into the table in one transaction. Rows wait on the worker's disk (its temp directory) until 64 MiB have gathered, are uploaded (`PUT`), and are copied into the staging table in one `COPY INTO` when the merge begins. Temporary objects go with the session, so a run that dies leaves none behind in Snowflake; the files it left on a worker's disk are removed by the next run's cleanup on that worker. A run canceled between its statements (its time limit passed, or its claim lost) rolls back rather than commit.
- Sessions opt out of Snowflake's DML error logging (`OPT_OUT_ERROR_LOGGING`), so a table with `ERROR_LOGGING = TRUE` can't have a merge skip the rows it can't write and succeed.
- Cancel stops the statement a run is waiting in (`SYSTEM$CANCEL_ALL_QUERIES` on its session), and its transaction rolls back.
- On a column whose type changes, `REBUILD` always keeps the old column and adds a new one ([below](#when-source-columns-change)): Snowflake converts a column in place only to a wider type of the same kind, which Ferryman does as a widening. Text has no length, so it never widens, and every integer is `NUMBER(38,0)`, so `integer` to `bigint` changes nothing.
- The Snowflake driver asks the cloud metadata services what it runs on, for its own telemetry; Ferryman turns that off by setting `SNOWFLAKE_DISABLE_PLATFORM_DETECTION=true` in the API's and workers' environment unless it is already set.

### When source columns change

Every run compares the source table with the destination table before it reads, and changes the destination to fit:

| The source… | The destination |
|---|---|
| gains a column | gains it too, empty in the rows already there. |
| widens a column's type (`integer` to `bigint`, `varchar(20)` to `text`, more numeric precision, `real` to `double precision`) | widens the column. |
| narrows a column's type | keeps its wider column, which holds every new value. |
| loses a column | keeps it, empty in new rows; the pipeline's page lists it as no longer in the source. |
| changes a column's type any other way (`text` to `integer`, `date` to `timestamp`) | follows the pipeline's **If a column's type changes** setting, below. |

**If a column's type changes** is set per pipeline, on the wizard's Behavior step:

- **`STOP`** (the default): the run ends with a configuration error naming the column and both types, and so does every later run until the destination column is changed by hand or the setting is changed.
- **`REBUILD`**: Ferryman changes the destination column itself, without losing a stored value:
  1. **Converted in place** when every stored value converts to the new type and back to itself unchanged (`integer` to `text`, `date` to `timestamp`). A `timestamp` that gains a time zone is read as UTC.
  2. **Otherwise kept:** the column is renamed `<column>_before_<yyyymmdd>`, with its values, and a new `<column>` of the new type is added. The next run reads the whole source, whatever the read strategy (an `INCREMENTAL` pipeline from the beginning, a `CDC` pipeline from a new snapshot), and fills the new column where it is empty, `APPEND` included. Until that run succeeds, every run reads in full.

  A rebuild is refused, as under `STOP`, for a primary-key column. On PostgreSQL it is refused for a column a view reads too; on SQL Server a view reads its columns by name, so it reads the new column, and only a schema-bound view or a computed column on the column stops the run. A Delta table has no views to refuse.

On SQL Server, a primary-key column's type can't change at all, not even widen: the run stops with a configuration error, and the column has to be changed by hand. Widening a column an index or a constraint uses stops the run the same way, except to a longer `nvarchar`; under `REBUILD`, such a column is kept and added anew rather than converted, and its index stays with the kept column.

On a Delta table, a widening or a rebuild rewrites the whole table in one commit, carrying every change that run needs, and the table's earlier files stay until a `VACUUM`. Its columns are nullable except the key's, whatever the source says.

Each run lists what it changed in the destination table in its details on the Runs page.

### When the destination holds less than the source

Some source columns can't be written whole, because the destination's type holds less:

| The source column | Written to | What is lost |
|---|---|---|
| SQL Server `datetime2`, `datetimeoffset` or `time` with seven fractional digits (the default) | PostgreSQL or Blob Storage | The seventh digit: both keep microseconds (a `time` on Blob Storage is a string of six digits at most, so a key already written stays the same key). The value is cut, never rounded. |
| `numeric` with no declared precision, or a scale past 38 (past 37 on Snowflake) | SQL Server, Blob Storage or Snowflake | Digits past the destination's scale (18 for an undeclared one, else 38, or 37 on Snowflake) are rounded half away from zero. |

On the wizard's **Schedule & review** step, pre-flight lists each such column among those copied, with both types. You accept it with the switch under the list before **Create pipeline** can be used, and the acceptance is saved with the pipeline, with your name and the time, and recorded in the audit log. When the column is in the primary key, the list says so: two source rows that differ only in what is lost become one row at the destination, and one of them is lost.

A run that finds a loss nobody accepted (the source column changed, the pipeline was made through the API without accepting it, or the pipeline is older than this check) writes as before, and the pipeline's page lists the columns with **Accept data loss**, for a role that may edit pipelines. An acceptance covers that column, that kind of loss, those two types and whether the column is in the key: a change to any of them is listed again.

A SQL Server destination table made before this release has `datetime2(6)` where the source has seven digits. Its next run widens such a column to `datetime2(7)` and writes the rows it reads again with all seven. A key column can't be altered on SQL Server, so it stays at six, its values cut as before, and the run lists it as a loss to accept.

## What the options mean

| Option | Values |
|---|---|
| Read strategy | `FULL_LOAD` reads the whole table. `INCREMENTAL` reads rows past a cursor column. `CDC` reads the change stream (Postgres) or change data feed (a Delta table), and on its first run takes a snapshot of the rows already there. `CHANGE_TRACKING` (SQL Server) reads the rows changed since the last run from change tracking, and on its first run takes a snapshot too. |
| Write mode | `APPEND` inserts rows that are not there yet. `MERGE` inserts or updates. `REPLACE` truncates and reloads. |
| Delete handling | `IGNORE` leaves deletes alone. `HARD_DELETE` removes rows. `SOFT_DELETE` stamps `_deleted_at` instead. |

Some combinations assume a complete snapshot that a partial read can't give, so they are not allowed. The wizard hides them and the API refuses them:

- `REPLACE` requires `FULL_LOAD`.
- `HARD_DELETE` requires `FULL_LOAD`, `CDC` or `CHANGE_TRACKING`, never `INCREMENTAL`.
- `SOFT_DELETE` requires `FULL_LOAD`, `CDC` or `CHANGE_TRACKING`, with `MERGE`.
- `CDC` and `CHANGE_TRACKING` require `MERGE`.
- `CHANGE_TRACKING` takes the table's primary key, or some of its columns, as the pipeline's key: change tracking reports a deleted row by that key alone.
- Every pipeline needs a primary key: writes are deduplicated on it. The source table's own primary key is used when it has one.
- When a pipeline's key is changed, the next run gives the PostgreSQL or SQL Server destination table a unique key on the new key columns. It drops the table's old primary key if that could refuse rows the new key allows, and the run's history says so. If something depends on the old primary key (a foreign key), the run stops with a configuration error instead, and the key has to be changed by hand. On SQL Server, a text column that joins the key is changed to a key column's type and case-sensitive collation, as one is made; one already holding values longer than 450 characters stops the run. On PostgreSQL, once the old primary key is gone, a row with no value in a key column stops the run with a configuration error, where it would otherwise be added again on every run. On a Delta table, such a row always stops the run. On a Delta table, a column that leaves the key allows nulls again.

Every destination table has `_extracted_at`, added by Ferryman: the read that last wrote the row, when it was first copied or last found changed. A pipeline with `SOFT_DELETE` also has `_deleted_at`, `NULL` for live rows, so filter on `_deleted_at IS NULL` downstream. Under `IGNORE` and `HARD_DELETE` the column isn't added; a table that already has it (made by an earlier version of Ferryman, or by a pipeline that soft-deleted before) keeps it and the rows it marked, and nothing writes to it again until the pipeline soft-deletes. A source column named `_extracted_at` or `_deleted_at`, or starting with `_dr_`, is refused, whatever the delete strategy.

Two more columns are lineage, each added only for a pipeline that turns it on (the wizard's Behavior step, or Edit):

- `_run_id`: the run that last inserted or changed the row, the id the Runs page shows. A row read again unchanged keeps the run that wrote its values; a soft-delete mark doesn't change it.
- `_first_seen_at`: when the row was first inserted. Changes, refills and soft-delete marks never move it, and a row that comes back after a soft delete keeps its first time. Under `REPLACE` every run inserts the rows anew, so it is that run's time.

Turned on for a pipeline that has already run, a column is added on its next run, empty in the rows already there: a first time for those can't be recovered. Turned off, it is kept, never dropped, and no longer written; the pipeline's page says so, as it does for `_deleted_at` once a pipeline stops soft-deleting. A source column named `_run_id` or `_first_seen_at` is refused only while the pipeline writes that column. If the table already has a column of that name with another type (one copied from the source before the lineage column was turned on), the run stops with a configuration error naming it: rename or drop that column, or turn the lineage column off. On Snowflake, under upper snake case, they are `_RUN_ID` and `_FIRST_SEEN_AT`.

Under `MERGE`, and for `CDC` and `CHANGE_TRACKING`, a row read again with every copied value as the destination already has it is not written: it keeps its `_extracted_at` and is not counted as updated. A run counts it as skipped. A `CDC` or `CHANGE_TRACKING` run counts as skipped every change it read that wrote nothing: such a row, a delete of a row the destination doesn't have or under `IGNORE`, a change a later one for the same row replaced, and a `TRUNCATE` with the changes before it. A run with nothing to insert, update or delete writes nothing (on Blob Storage, no Delta commit); rows the source no longer has are still deleted or marked. An `INCREMENTAL` run reads its last row again every time, so this is what most runs with nothing new do. Text is compared exactly, case and trailing spaces included; numbers by value, so `1.0` and `1.00` are the same, and so are `0.0` and `-0.0`; on Postgres, so are two `jsonb` values whose numbers differ only in their scale (`{"a": 1.0}` and `{"a": 1.00}`). A row changed only in one of those ways keeps the value the destination already has.

Under `SOFT_DELETE`, `_deleted_at` is set when the row was first found deleted, and cleared when the row comes back. `FULL_LOAD` marks the rows a run no longer finds. `CDC` and `CHANGE_TRACKING` mark the rows the source deletes. A source `TRUNCATE` (Postgres `CDC`) marks every row not inserted again after it. A re-snapshot (a first run, a restart, a lost position) marks the rows the source no longer has. A delete for a row the destination never had is skipped, never written as a row holding only its key.

A read of the whole table that finds no rows, under `REPLACE`, `HARD_DELETE` or `SOFT_DELETE`, is far likelier a source problem (a revoked grant, a row-level security policy, a view that came back empty) than an emptied table. So it fails, and is retried, while the destination still has rows it would remove or mark. Under `SOFT_DELETE` those are the rows not already marked. An empty destination, or one whose rows are all marked already, takes the empty read and the run succeeds. This covers a `FULL_LOAD` run and a `CDC` or `CHANGE_TRACKING` run that reads the table whole again. If the source really is empty and the run keeps failing, clear the destination table yourself (under `SOFT_DELETE`, setting `_deleted_at` on its live rows does it and keeps their history). A source `TRUNCATE` that `CDC` reads is a change, not an empty read, and is applied.

## Postgres CDC prerequisites

On the source server:

- `wal_level = logical` (changing it needs a restart).
- The `wal2json` output plugin installed.
- From Postgres 16.15, `wal2json` listed in `output_plugin_libraries`.
- A source user with the `REPLICATION` attribute.

The wizard shows this list when you pick CDC, and its pre-flight check verifies it against the live source.

## Delta CDC prerequisites

On the Delta table in Blob Storage:

- Its change data feed on: `delta.enableChangeDataFeed = true`.
- No deletion vectors. deltalake 1.6.6 crashes reading a deletion-vector delete's changes from a file of several row groups ([delta-io/delta-rs#4948](https://github.com/delta-io/delta-rs/issues/4948), fixed but not yet released), and reports the wrong rows when a file with a deletion vector is removed or restored ([delta-io/delta-rs#4946](https://github.com/delta-io/delta-rs/issues/4946), open). Read such a table with `FULL_LOAD` (with `HARD_DELETE` for deletes) or `INCREMENTAL` until a release fixes both.
- No column mapping: deltalake can't read a column-mapped table's change data feed.

Pre-flight checks these, and every run checks them again, so a table that turns deletion vectors on fails its next run as a configuration error rather than reading wrong rows. A run whose changes can't be read reads the table whole and deletes, under `HARD_DELETE`, the rows it no longer has, as a Postgres CDC pipeline re-snapshots: no run yet, the feed turned off for part of the range, the log or change files vacuumed, or a table replaced by one with fewer versions. A run holds the changes since the last one in memory, as Arrow, before writing them.

## SQL Server change tracking prerequisites

On the source database, for `CHANGE_TRACKING`:

- Change tracking on for the database:
  ```sql
  ALTER DATABASE [app] SET CHANGE_TRACKING = ON (CHANGE_RETENTION = 7 DAYS, AUTO_CLEANUP = ON)
  ```
- Snapshot isolation allowed on the database, since each run reads its changes in a snapshot transaction, as Microsoft recommends:
  ```sql
  ALTER DATABASE [app] SET ALLOW_SNAPSHOT_ISOLATION ON
  ```
- A primary key on the table, and change tracking on for it:
  ```sql
  ALTER TABLE [dbo].[orders] ENABLE CHANGE_TRACKING
  ```
- The source user allowed to read the table's changes (besides `SELECT`):
  ```sql
  GRANT VIEW CHANGE TRACKING ON [dbo].[orders] TO [ferryman]
  ```

Ferryman never runs these itself: turning change tracking on for a table needs `ALTER` on it, and takes a lock that blocks the table's readers and writers until it is done. Pre-flight checks each one, and so does every run; one that is missing stops the run as a configuration error whose message gives the statement to run, with the database, table and user filled in. Running the statements is the same on SQL Server, Azure SQL Database and Azure SQL Managed Instance.

The first run reads the table whole and records change tracking's version, and each later run reads the rows changed after it, in one snapshot transaction: a row's current values for an insert or an update, its key for a delete, and a key that changed as a delete of the old key and an insert of the new one. A run that finds its version older than what change tracking still keeps (the pipeline paused for longer than `CHANGE_RETENTION`, or change tracking turned off and on for the table), or newer than the database's (restored from an older backup), reads the table whole again and deletes, under `HARD_DELETE`, the rows the source no longer has, as a CDC pipeline re-snapshots. Keep `CHANGE_RETENTION` longer than the longest a pipeline might be paused or failing. A view can't be change-tracked: read its table.
