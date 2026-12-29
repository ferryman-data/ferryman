# Connectors

A connector reads from or writes to one kind of database or storage. This page lists the sources and the destinations, what each one supports, and what each one needs from the server it connects to.

## Sources

| Connector | Read strategies | Notes |
|---|---|---|
| PostgreSQL | `FULL_LOAD`, `INCREMENTAL`, `CDC` | CDC uses logical replication through the `wal2json` plugin, with one replication slot per pipeline. See [CDC prerequisites](#postgres-cdc-prerequisites). It signs in with a password or an Azure or AWS [cloud credential](./cloud-sign-in.md). |
| SQL Server / Azure SQL | `FULL_LOAD`, `INCREMENTAL`, `CHANGE_TRACKING` | `CHANGE_TRACKING` reads SQL Server's change tracking. See [SQL Server change tracking prerequisites](#sql-server-change-tracking-prerequisites). It signs in with SQL authentication over TLS, or with an Azure [cloud credential](./cloud-sign-in.md) (Microsoft Entra). See [Reading SQL Server](#reading-sql-server). |
| MySQL / MariaDB | `FULL_LOAD`, `INCREMENTAL`, `CDC` | CDC reads the server's binary log, by file and position. See [MySQL CDC prerequisites](#mysql-cdc-prerequisites). It signs in with a user and password. It is a source only. See [Reading MySQL and MariaDB](#reading-mysql-and-mariadb). |
| Azure Blob Storage | `FULL_LOAD`, `INCREMENTAL`, `CDC` (Delta tables) | Reads a folder of CSV, Parquet, JSON Lines or JSON files, or a Delta table, from a container. It signs in with a SAS token, an Azure [cloud credential](./cloud-sign-in.md) or anonymously. See [Reading Blob Storage](#reading-blob-storage). |
| Amazon S3 | `FULL_LOAD`, `INCREMENTAL`, `CDC` (Delta tables) | Reads a folder of CSV, Parquet, JSON Lines or JSON files, or a Delta table, from a bucket. It signs in with an access key, an AWS [cloud credential](./cloud-sign-in.md) or anonymously. It is a source only. See [Reading Amazon S3](#reading-amazon-s3). |
| Azure Cosmos DB | `FULL_LOAD`, `INCREMENTAL`, `CDC` | Reads a container's documents through the NoSQL API. It signs in with an account key or an Azure [cloud credential](./cloud-sign-in.md). It is a source only. See [Reading Azure Cosmos DB](#reading-azure-cosmos-db). |

![The Azure Blob Storage connection form](./screenshots/connection-blob.png)

### Reading SQL Server

- `CHANGE_TRACKING` reads SQL Server's change tracking, which reports inserts, updates and deletes. It needs no CDC agent and no `sysadmin`.
- A `datetime2`, `datetimeoffset` or `time` keeps all seven of its fractional digits, as far as the destination can hold them (see [when the destination holds less than the source](#when-the-destination-holds-less-than-the-source)).
- The connector needs the Microsoft ODBC Driver 17 or 18 for SQL Server. The API and worker images include 18.
- A table with a primary key is read in pages, so a long read holds no locks while rows are written. The page size is the connection's "Rows per query", 10,000 by default.
- An `INCREMENTAL` run that reads past its watermark is paged only when an index orders the table by the cursor and then the primary key. On a table clustered on its primary key, an index on the cursor alone is enough. Without such an index, the run reads in one query.

### Reading Blob Storage

The Blob Storage connector reads files, or a Delta table, from a container of a storage account. Each folder is a stream, and the pipeline chooses the file format and which files to read.

**What it reads**

- The connector reads a folder of CSV, Parquet, JSON Lines or JSON files, or a Delta table, from a container.
- It reads these files:

  | Format | Extension | Notes |
  |---|---|---|
  | CSV | `.csv` | |
  | Parquet | `.parquet` | |
  | JSON Lines | `.jsonl`, `.ndjson` | One object per line. |
  | JSON | `.json` | One object per file. A file can be up to 64 MiB. |

- Subfolders are included. Names that start with `_` or `.` are skipped.
- A CSV or JSON Lines file can be gzip-compressed if its name has `.gz` after its extension (`.csv.gz`, `.jsonl.gz`, `.ndjson.gz`). The same pipeline reads it together with the plain files of its format, and the `_file` value of its rows is its whole name. If a `.gz` file isn't readable as gzip, the run fails as a configuration error that names the file.
- A blob in the archive tier can't be read, and the run ends with an error that names the blob. Rehydrate the blob to the hot or cool tier, or move it out of the folder.
- On an account with a hierarchical namespace (Data Lake Storage), a directory is never read as a file, even when it is named like one. For example, Spark's output `2026-11.csv/part-0000.csv` is read as the file `part-0000.csv`.
- Each folder is a stream. `*` is the whole container, meaning its top level and every folder. Use it for a dated layout such as `2026/05/04/`.
- If the folder you read has a Delta table under it, the run reads the files around the table and leaves the table's files alone.

**Choosing the folder in the wizard**

- **Folder** takes a path you type (`sales/2026`), or opens a list that you can walk down. The list first shows the folders at the top level, then the folders inside the one you choose.
- Ferryman asks Storage for each level only when you open it, so a container of any size lists quickly.
- If you type while the list is open, the list narrows to the names that start with what you typed.
- **Read …** takes the folder you are in, with every folder under it.

**The pipeline's file settings**

The pipeline, not the connection, picks these settings:

- **The file format.** It is prefilled with the format that most of the folder's files have. Files of other formats are left out.
- **File names containing** sets which files to read, by name. The match is case-sensitive and uses the file's own name. If a folder mixes kinds of file, use one pipeline per kind.
- **Files per run** sets how many files one run of an `INCREMENTAL` read takes, oldest first. The next run is queued at once and starts where the last one stopped, as with **Rows per run** ([backfilling in parts](./using.md#backfilling-a-large-table-in-parts)). Leave it blank, or set 0, for no limit. A full load reads every file, and a Delta table has no such setting.
- **For CSV**, four more settings:

  | Setting | Choices |
  |---|---|
  | Delimiter | Comma, semicolon, tab, pipe or another single character |
  | Whether the first row names the columns | If it doesn't, the columns are `column_1`, `column_2`, … |
  | Quote character | Double, single or none |
  | Encoding | UTF-8, UTF-16, Latin-1 or Windows-1252 |

Once the pipeline exists, you can change only **Find new files by** (below) and **Files per run**. To remove a file limit from an existing pipeline, set it to 0, because a box left blank keeps the limit the pipeline has.

Quoting is optional per field, but Ferryman reads it strictly. If a field opens with the quote character without being properly quoted (`'90s` under single quotes), the run fails as a configuration error that names the file and line. Ferryman fails the run rather than merge rows.

**Sign-in:** use one of these:

- a SAS token with Read and List. To read the change feed, it must be an account SAS;
- an Azure [cloud credential](./cloud-sign-in.md) with Storage Blob Data Reader. Its token is renewed during a long read;
- anonymous access, for a container whose public access level is Container.

**How a run reads**

- A run lists its folder in up to `FERRYMAN_BLOB_READ_CONCURRENCY` parts at once (8 by default), using `startFrom` in Storage's List Blobs.
- It fetches up to that many files at once, each over a kept-open connection. It takes the folder's rows in order, oldest file first.
- A request is retried if it can't connect, loses its connection, or gets one of Storage's busy or server errors (408, 429, 5xx). The run tries it up to five more times over about 30 seconds, or after Storage's `Retry-After`. A refusal (403, a missing container) fails at once.
- Every row gets `_file`, `_file_row` and `_file_modified_at`.

**`INCREMENTAL` and finding new files**

`INCREMENTAL` follows `_file_modified_at` only. Each run reads the files changed since the last run, and a changed file is read again whole. The newest files are read right away, because a run doesn't hold them back for the next one.

To catch files that appear late, each run looks back 10 minutes:

- The run starts 10 minutes before the newest file read so far and skips the files in that window that it already read, matching them by name and ETag. This way it still reads a file that was listed late with an older time, or a file rewritten under the same name.
- When the run reads a late file, it also reads again the files after it in those 10 minutes, oldest first. Files with the same time are read in name order. If both files have a row, the newer file's value is kept.
- A file whose time is more than 10 minutes behind a file already read isn't read.
- After a Restart or a refill (the full read that fills a rebuilt column), the files in those 10 minutes are read again. Rows are matched on the key, so no row is duplicated.

**Find new files by** sets how a run finds new files. It is the one file setting besides **Files per run** that you can change on an existing pipeline:

- **Listing the folder** (the default) lists the whole folder on every run.
- **The account's change feed** reads the storage account's [blob change feed](https://learn.microsoft.com/azure/storage/blobs/storage-blob-change-feed) for the files created since the last run, then reads those files' current properties. The run lists nothing, so its cost depends on how many files are new and not on the folder's size.

The change feed has these requirements and limits:

- The feed must be turned on, with **Enable blob change feed** under the account's **Data protection**. An account with a hierarchical namespace has no feed.
- The sign-in must be able to read the feed's `$blobchangefeed` container. Use an account SAS with Read and List on the blob service, or Storage Blob Data Reader on the account or on that container.
- If the feed was never turned on, the run fails as a configuration error that says so. Creating the pipeline fails the same way.
- If the feed's newest segment is more than three hours old, the run lists the folder. Azure writes no segment while no blob in the account changes, and none once the feed is turned off, so the feed alone can't say whether files are missing from it.
- If the feed was turned off and on again while the pipeline was paused, the files created in between aren't in it. Restart the pipeline to read them.
- A file is found an hour or two after it lands, once the feed's published segments are 30 minutes past it.
- The feed doesn't record appends. A run asks for each append blob by name while it is still being written to, and reads it again whole when it has grown. An append blob that has been quiet for more than a day is no longer checked, so choose **Listing the folder** if files are appended to later than that.
- The feed finds only created and rewritten files. If only a file's metadata or properties changed, the file isn't read again, although a listing would read it.
- Some runs list the folder once instead of reading the feed. These are the first run, a run after a Restart, a refill, and a run whose saved position the feed no longer covers. The feed stops covering a position because of its retention, or because the feed was turned on less than about two hours before.
- A `FULL_LOAD` always lists.

**Columns**

Columns and types come from the folder's 20 newest files:

- CSV columns are text, and an empty field is read as NULL.
- JSON Lines and JSON types follow the values. Numbers are kept exactly, and nested values become `jsonb`.
- With **Columns: The whole object**, each JSON object lands whole in one `jsonb` column, `payload`, whatever fields it has. Key the pipeline by `_file` for `.json`, and by `_file` and `_file_row` for JSON Lines.
- Parquet files keep their own columns and types.
- If files disagree on a column's type, the column takes a type that holds every value of both. Doubles beside `bigint` or decimal values become `numeric` without a fixed precision, so no digit is lost.

The files have no primary key for Ferryman to take, so you pick one. `_file` and `_file_row` together identify a row by its place.

When the columns are read depends on what you are doing:

- **Setting a pipeline up.** For the wizard's columns and its check before **Create**, Ferryman lists only the folder's first 5,000 names, in name order. For a larger folder, the columns therefore come from the 20 newest of those files, not the 20 newest of the folder, and the wizard says so. The first run reads the folder's newest files and adds any column they have. With **Columns: The whole object** the columns are already known, so setting up lists nothing.
- **Editing a pipeline.** An `INCREMENTAL` pipeline takes the columns that its last run saved. A full load reads the columns as a run does.
- **Running an `INCREMENTAL` pipeline.** The pipeline keeps its columns from run to run and adds what the folder's 20 newest files have.

A file might not fit the pipeline's columns. It might be an older file with a column that the newer files dropped, or it might hold a value that its column's type can't hold. What happens depends on the read:

- **`INCREMENTAL`:** the run ends before that file and succeeds with the files before it. The next run, queued at once, adds the column or widens the type and reads on.
  - A widened type follows the pipeline's **Type changes** setting ([when the source's columns change](#when-source-columns-change)).
  - If the pipeline has a column list (**Columns copied**), an extra column is left out instead.
  - With **Append**, this holds only when the file's first row is the one that doesn't fit ([Limits](./limits.md)).
- **A full load, or the full read that fills a rebuilt column:** neither has a next run to carry on in. A file that doesn't fit the 20 newest fails the run as a configuration error ([Limits](./limits.md)).

**A Delta table**

- A folder with a `_delta_log` is read as the table, never as its Parquet files. A run reads the table's current rows, and it handles deletion vectors and column mapping.
- The columns and types come from the table's schema. `_delta_version` (the table version read) takes the place of the file columns.
- The wizard doesn't list the table's partition folders as folders to read.
- `INCREMENTAL` on a Delta table follows a column of the table, as on Postgres. You can use any integer, decimal, float, text, date or timestamp column, such as `updated_at`. It needs a column that the table's writers keep up to date.
  - Each run reads from the last run's highest value onward (`>=`, or `>` under `APPEND`), plus the rows where the column is NULL.
  - A run doesn't open files whose statistics rule out its range.
  - Deletes reach the destination only under `FULL_LOAD` with `HARD_DELETE` or `SOFT_DELETE`.
- `CDC` reads a Delta table's change data feed. The first run reads the whole table and records its version. Each later run reads the changes after that version, including deletes. If an update changes a row's key, the old key is removed at the destination. See [Delta CDC prerequisites](#delta-cdc-prerequisites).

### Reading Amazon S3

The S3 connector reads a bucket's folders the same way the Blob Storage connector reads a container's. The file formats and settings, the columns added to every row, the incremental reads and the Delta tables are all the same. Everything under [Reading Blob Storage](#reading-blob-storage) applies, with a bucket where it says container. These are the differences:

- **Region.** The connection names the bucket's AWS region, and Ferryman reads from `s3.<region>.amazonaws.com`. A bucket in another region is refused with a message that says to change the region. One connection reads the buckets of one region.
- **Sign-in.** Use one of three:
  - an IAM access key (its id and its secret) on the connection;
  - an AWS [cloud credential](./cloud-sign-in.md#amazon-s3), with or without a role;
  - nothing, for a bucket that allows anonymous reads. The connection must then name the bucket.
- **Permissions.** The key or role needs `s3:ListBucket` on the bucket and `s3:GetObject` on its objects. If you leave Bucket blank on the connection to choose a bucket per pipeline, it also needs `s3:ListAllMyBuckets`.
- **Finding new files.** An `INCREMENTAL` run always lists the folder. S3 has no change feed, so the **Find new files by** setting isn't offered.
- **Large uploads.** S3 dates an object uploaded in parts from the start of its upload, so it can appear hours behind files already read. A run therefore looks back one day for objects uploaded in parts, and 10 minutes for the others. If a run finds such an object, it also reads every file after it again, so that the newer file's rows are kept. An upload that took longer than a day isn't read.
- **Archived objects.** An object can't be read if it is in S3 Glacier Flexible Retrieval or Deep Archive, or if S3 Intelligent-Tiering has archived it. The run ends with an error that names the object. Restore the object, or move it out of the folder. Glacier Instant Retrieval reads like any other class.
- **Listing speed.** S3 lists 1,000 files per request, one request after another. A folder of several hundred thousand files takes minutes to list on every run.
- **Not supported:** writing to S3, S3-compatible services at other addresses (MinIO, Cloudflare R2), the AWS China and GovCloud regions, and a key taken from the worker's own environment or instance role.

### Reading Azure Cosmos DB

The Cosmos DB connector reads the documents of a container through the NoSQL API. Each container is a stream and each document is a row.

**What it reads**

- The connector reads a container of an account's NoSQL API (formerly the SQL API), from `<account>.documents.azure.com`. The connection names the account and, optionally, the database. Each container is a stream.
- To read Cosmos DB for PostgreSQL, use the PostgreSQL connector. Ferryman doesn't read the MongoDB, Cassandra, Gremlin and Table APIs.
- Every request goes to the account's own host. The client doesn't follow the account's regional endpoints, so a multi-region account is read from its primary region.

**Rows and the key**

- A row is a document. Its columns are `_partition_key`, `id`, `_ts` (when the document last changed, in seconds since 1970), then its properties. Cosmos DB's own `_rid`, `_self`, `_etag` and `_attachments` are left out.
- An `id` is unique only within its logical partition, so the key is `_partition_key` and `id` together. The wizard preselects both. In a container partitioned by `/id`, `id` alone is a key.
- `_partition_key` holds the document's values for the container's partition key paths, as a JSON array. It is `["eu"]` for `/region`, and `["t1",7]` for a hierarchical key `/tenant`, `/user`. A path that the document doesn't have becomes `{}` (`[{}]`). A NUL in a value is kept as `\u0000`, so two different partition keys can't become one.
- If a document has a property named `_partition_key`, the run fails as a configuration error. Read that container with **Columns: The whole document**.

**Columns** (a pipeline setting, fixed once it exists)

- **One per property** (the default) gives you a column for each top-level property of the container's 1,000 newest documents, typed from their values.
  - Numbers are kept exactly, as `bigint`, or as `numeric` when they have a fraction. The other types are text, `boolean`, and `jsonb` for nested objects and arrays.
  - Each run samples again, so a new property becomes a column.
  - If a document has a property that the sample doesn't have, or a value that doesn't fit its column's type, the run fails as a configuration error that names the document and property.
- **The whole document** puts each document whole in one `jsonb` column, `payload`, whatever properties it has, beside `_partition_key`, `id` and `_ts`. Ferryman doesn't sample anything. Choose it for a container whose documents don't share their properties.

**Sign-in:** use the account's key (its read-only key is enough), or an Azure [cloud credential](./cloud-sign-in.md) with a Cosmos DB data-plane role. The credential's token is renewed during a long read.

**How a run reads**

These apply to every read:

- A refusal fails the run, and the run is retried. A refusal is a wrong key, a role not yet granted, or throttling past the client's retries. A database or container that doesn't exist is a configuration error.
- **Documents per request** (a pipeline setting, 1 to 1,000, default 1,000) is the most documents one request reads, for every read that the pipeline makes. Lower it for a container of large documents, or one with little throughput to spare. Each request is then cheaper and takes less of the worker's memory, the read is slower, and the total cost is about the same. Unlike **Columns**, you can change it on an existing pipeline, and the next run uses it.

`FULL_LOAD` and `INCREMENTAL`:

- `FULL_LOAD` reads every document. Deletes reach the destination with `HARD_DELETE`, `SOFT_DELETE` or `REPLACE`.
- `INCREMENTAL` follows `_ts` only. Under every write mode, each run reads the documents whose `_ts` is at or past the last run's highest, because `_ts` counts whole seconds and a document can change later in that second. Rows are matched on the key, so the documents read again aren't duplicated. Deletes don't reach the destination under `INCREMENTAL`.
- An `INCREMENTAL` run takes only the documents changed at least a minute before the run began, by Cosmos DB's own clock. A query reads the container page by page with no snapshot. Without the wait, a document changed while a run pages through would be stamped behind what the run reads, and be missed. With the wait, that document is left for the next run. The newest minute's changes therefore always wait for the next run.
- These reads go through the container's physical partitions in turn, one read at a time, with at most 1,000 documents per request. Cosmos DB charges request units for each request by what it returns. A `FULL_LOAD` of a large container costs about what reading every document costs, so give the container the throughput it needs or schedule the read for a quiet time. The client waits out throttling (429) and retries the request.

`CDC`:

- `CDC` reads the container's change feed in its latest version mode. Every account has that mode on, so there is nothing to turn on.
- The first run reads every document from the container's beginning. Each later run reads only the documents created or changed since the last run, from the place in the feed that the last run saved. So `CDC` has no minute's wait and reads no second twice. A document changed several times between runs arrives once, in its current state.
- The change feed never reports a delete. A document deleted in Cosmos DB stays in the destination, so a `CDC` pipeline takes only the delete handling `IGNORE`. To carry deletes, use `FULL_LOAD`, or have the application mark a document deleted instead of removing it.
- A `CDC` run also reads the change feed one physical partition per request, and each request returns that partition's next changes. It is not a query that fans out. It costs about what the changed documents cost, plus one small request for each partition that had nothing new. Unlike the other reads, it reads several partitions at once.
- **Ranges read at once** (a pipeline setting, 1 to 16, default 4) is how many of the container's physical partitions a `CDC` run fetches from at the same time, each on a connection of its own.
  - A higher number reads a large container sooner and draws more request units per second, from that many partitions at once. The total is about the same.
  - The worker holds a page of documents for each range. Set it to 1 to read one partition after another.
  - Rows reach the destination on one connection whatever the setting. Once writing is the slower part, more readers add nothing.
  - You can change it on an existing pipeline.
- The first `CDC` run finds the container's partitions and saves a place in the feed for each. If Cosmos DB later splits a partition, the partition is still read in full, from where its parent stopped, but its two halves share one reader and are read in turn. Restarting the pipeline from the beginning finds the partitions again.
- A `CDC` run stops when the feed has nothing more. In a container that is written faster than it can be read, each partition's reader stops once it has read up to the moment the run began, and the next run carries on from there.
- If the container is deleted and created again under the same name, the next `CDC` run reads the new container from its beginning. Rows that the old container put in the destination stay.
- **Documents per run** (a pipeline setting, off by default) caps a `CDC` run. A run stops asking for documents once it has read that many. The next run is queued at once and starts where the last one stopped, as with **Rows per run** ([backfilling in parts](./using.md#backfilling-a-large-table-in-parts)). Use it for a large container's first run, so that a lost connection costs one part and not the whole read.
  - A request already made is kept whole, so a run reads past the cap by less than one request for each of the **Ranges read at once**. With 1,000 documents per request and 4 ranges, that is up to 3,999 more.
  - The cap is one total for the run, shared by the ranges read at once. It is not a number for each partition. Each part begins with the partition after the ones the last part reached, so no partition waits behind the same busy ones run after run.
  - You can change it on an existing pipeline. To remove the cap, set it to 0, because a box left blank keeps the cap the pipeline has.
  - It caps `CDC` only. A `FULL_LOAD` or `INCREMENTAL` pipeline is refused with it. There is no **Rows per run** cap for a container, and the wizard doesn't offer one.

**The container's size, with each run**

- Open a run's row on the pipeline's page to see what Cosmos DB reported about the container when the run read it. The row shows the container's number of documents and its size. Where the service gives them, it also shows each physical partition's documents and size, and the size of that partition's largest partition key. A partition key is never named, because its values are your data.
- These figures come with the one request that a run already makes for the container's partition key, so they add no request and no query. They are Cosmos DB's own estimates. The largest partition key's size comes from a sample, and Cosmos DB may leave out keys holding less than 1 GB.
- The same row says how many request units the run's own reads were charged. That is the sum of what Cosmos DB reported for each request, including the sample that types the columns. Use it to see what a change to **Documents per request** does.
- Ferryman doesn't count documents itself, and it doesn't record the container's throughput. Each of those would cost a query or a second request.

### Reading MySQL and MariaDB

The MySQL connector reads the tables and views of one database on a MySQL or MariaDB server. It is a source only.

**What it reads**

- The connector reads the tables and views of one database of a MySQL or MariaDB server. Each table is a stream. The connection names the database, or leaves it empty for each pipeline to choose one. The server's own databases (`mysql`, `sys`, `information_schema`, `performance_schema`) aren't offered.
- It is tested against MySQL 8.4 and MariaDB 11.4. Services that speak MySQL's protocol (Amazon RDS and Aurora, Azure Database for MySQL, Cloud SQL) connect the same way, but none of them is in the tests.
- The wizard preselects the table's primary key. For a view, you pick the key and accept it ([keys and views](#keys-and-views)).

**Types**

| MySQL or MariaDB | Copied as |
|---|---|
| `tinyint`, `smallint`, `year` | `smallint` (a `tinyint(1)` too: it is a number, not a boolean) |
| `mediumint`, `int` | `integer` |
| `bigint` | `bigint` |
| unsigned `tinyint` | `smallint` |
| unsigned `smallint`, `mediumint` | `integer` |
| unsigned `int` | `bigint` |
| unsigned `bigint` | `numeric(20,0)` |
| `decimal(p,s)` | `numeric(p,s)` |
| `float`, `double` | `real`, `double precision` |
| `char(n)`, `varchar(n)` | `character varying(n)` |
| `text` of any size, `enum`, `set`, MariaDB's `inet4` and `inet6` | `text` (a `set` as its members joined by commas, in the order the column declares them) |
| `json` | `jsonb` |
| `date`, `datetime`, `time` | `date`, `timestamp`, `time` |
| `timestamp` | `timestamp with time zone`, read in UTC whatever the server's time zone |
| `binary`, `varbinary`, `blob` of any size, `bit`, the spatial types | `bytea` (a spatial value in the server's own binary form) |
| MariaDB's `uuid` | `uuid` |

Any other type is copied as text.

**Sign-in:** use a user and password. There is no cloud credential sign-in. **SSL mode** sets the encryption:

| SSL mode | What it does |
|---|---|
| `preferred` (the default) | Encrypts when the server offers it. |
| `required` | Always encrypts. |
| `verify-ca` | Always encrypts, and checks the server's certificate against the certificate authorities that the worker's and the API's hosts trust. |
| `verify-identity` | As `verify-ca`, and checks the server's name too. |
| `disabled` | Never encrypts. |

**How a run reads**

- `FULL_LOAD` reads the whole table in one streamed query, so the worker never holds the table in memory.
- `INCREMENTAL` follows a cursor column, as on Postgres. Each run reads from the last run's highest value onward (`>=`, or `>` under `APPEND`), plus the rows whose cursor is NULL.
- With **Rows per run**, each part reads in cursor order and then key order, with NULL cursors first. Give the table an index on the cursor column and then the key ([Limits](./limits.md)).
- `CDC` reads the binary log ([MySQL CDC prerequisites](#mysql-cdc-prerequisites)).
- A wrong password, or a user that the server doesn't know, is a configuration error. If the server can't be reached, the run fails and is retried.

### Keys and views

Every pipeline writes on a key, and the destination keeps one row per key. PostgreSQL, SQL Server and MySQL declare which columns identify a row, through a table's primary key and its unique indexes. Ferryman reads those declarations, and a pipeline's key is one of three kinds:

- **A key the table declares.** The wizard offers the primary key and every unique key whose columns all refuse `NULL`. Any of them can be the pipeline's key, and Ferryman asks nothing more.
- **Columns you pick on a view, or on a table with no key.** The database can't confirm that they identify a row, so the key is **unverified**. You have to accept it before the pipeline can run.
- **Other columns on a table that has a key.** This key is also unverified, and it sets aside a key that the database vouches for. So it also needs the **Use other columns as a pipeline's key** permission (`pipelines:override_key`). Admins hold it, and a custom role can be given it.

An unverified key matters because the destination keeps one row per key. If two source rows share a key, one silently replaces the other. Ferryman guards against that in these ways:

- The pipeline records who accepted the key and when, and its page shows it. The acceptance covers those columns only. If you change the key, it has to be accepted again.
- Every run checks the rows it reads. If two rows have the same key, or a row has no value in a key column, the run stops with a configuration error before anything reaches the destination table. The error names the key columns, never a row's values.
- `CDC` and `CHANGE_TRACKING` never take an unverified key, because the database reports a change by a key of its own.
- **Rows per run** isn't offered with an unverified key. A capped read carries on after the last key it read, so it would skip a second row that shares that key.

The check sees the rows of one run. A full load reads every row, so it finds every duplicate. An incremental run reads only the new rows. So if a new row repeats a key that an earlier run copied, it still replaces the older row, as an update would.

A **view** is read like a table, with `FULL_LOAD` or `INCREMENTAL`. Each run reads the view whole or from its cursor onward, because a view can't be read in parts. A view declares no key, so its key is always unverified. An incremental read of a view costs what the view's query costs on each run, because the cursor column has no index of its own to use. PostgreSQL's materialized views aren't offered.

A run can find that nobody accepted its key, when the source table lost its key after the pipeline was created. The run then stops with a configuration error that says to accept the key in the pipeline's settings.

### What a connection's check asks

Before you save a connection, and when you test it, Ferryman asks each connector what its credentials may do. It creates nothing to find out.

| Connector | As a source | As a destination |
|---|---|---|
| PostgreSQL | usage of the schema, and that it may read its tables (`has_schema_privilege`, `has_table_privilege`) | usage of the schema and the right to create tables in it |
| SQL Server, Azure SQL | the right to read the schema's tables, or some columns of one (`HAS_PERMS_BY_NAME`) | `CREATE TABLE` in the database and `ALTER` on the schema, and `SELECT` and `INSERT` on the schema. Without `UPDATE` or `DELETE` the check warns (see below) |
| MySQL, MariaDB | that the database is there for the user. Which of its tables the user may read is not checked, because MySQL can only be asked by reading them | |
| Snowflake | | connecting checks the database and warehouse. What the role may create is not checked |
| Blob Storage | connecting lists the container | not checked, because Ferryman can't ask about writing without writing |
| Cosmos DB | connecting reads the database | |

A failure names the user and what it lacks, with the `GRANT` that gives it.

On a SQL Server destination:

- A table that Ferryman creates in the schema belongs to the schema's owner.
- If the user lacks `UPDATE` or `DELETE`, the check warns, and you decide whether to save.
- `UPDATE` is needed by a pipeline that merges or soft-deletes, and by any pipeline when a column is rebuilt for a changed type.
- `DELETE` is needed by a pipeline that hard-deletes.
- A pipeline that only appends and ignores deletes needs neither, until a column is rebuilt.

SQL Server shows a user only the tables on which the user holds some right. A schema in which the user may read nothing therefore looks empty to the user, and the check reports it that way.

## Destinations

Every destination takes the same write modes and delete handling. The sections after the table describe what each destination creates, how it maps types and how it signs in.

| Connector | Write modes | Delete handling | Notes |
|---|---|---|---|
| PostgreSQL | `APPEND`, `MERGE`, `REPLACE` | `IGNORE`, `HARD_DELETE`, `SOFT_DELETE` | Creates the table if it is missing, and can write into a table that already exists. It signs in with a password or an Azure or AWS [cloud credential](./cloud-sign-in.md). See [Writing to PostgreSQL](#writing-to-postgresql). |
| SQL Server / Azure SQL | `APPEND`, `MERGE`, `REPLACE` | `IGNORE`, `HARD_DELETE`, `SOFT_DELETE` | Creates the schema and the table if they are missing, and can write into a table that already exists. It signs in with SQL authentication over TLS or an Azure [cloud credential](./cloud-sign-in.md). See [Writing to SQL Server](#writing-to-sql-server) and [the limits](./limits.md). |
| Azure Blob Storage | `APPEND`, `MERGE`, `REPLACE` | `IGNORE`, `HARD_DELETE`, `SOFT_DELETE` | Writes a Delta table into a folder of a container. It signs in with a SAS token or an Azure [cloud credential](./cloud-sign-in.md). See [Writing to Blob Storage](#writing-to-blob-storage) and [the limits](./limits.md). |
| Snowflake | `APPEND`, `MERGE`, `REPLACE` | `IGNORE`, `HARD_DELETE`, `SOFT_DELETE` | Writes a table into a schema of a database. It signs in with a key pair, as a service user. Each run resumes the connection's warehouse. See [Writing to Snowflake](#writing-to-snowflake) and [the limits](./limits.md). |

### Writing to PostgreSQL

- Ferryman creates the table if it is missing, adds columns that the source gains and widens compatible column types. It never drops columns. It can write into a table that already exists.
- Names are limited to Postgres's 63 bytes. A source table with a longer name needs a destination table name of its own.
- Leave a source column with a longer name out of the columns copied. Otherwise the run stops as a configuration error that names the column.
- In a table that existed before the pipeline, the run stops as a configuration error if the pipeline copies a generated column, or a `GENERATED ALWAYS AS IDENTITY` column that isn't part of the key. The database won't take the source's values there.
- PostgreSQL doesn't let a column change its type while a view uses it. If the source widens such a column, the run stops as a configuration error that says so. Drop the view, run the pipeline, and create the view again.

### Writing to SQL Server

**What it needs**

- SQL Server 2016 or later, Azure SQL Database or Managed Instance, on a database at compatibility level 130 or later (the default from 2016).
- `db_ddladmin`, `db_datareader` and `db_datawriter` on the database.
- The Microsoft ODBC Driver 17 or 18 for SQL Server. The images include 18.

**Tables and types**

Ferryman creates the schema and the table if they are missing, adds and widens columns as on PostgreSQL, and can write into a table that already exists. Names may be 128 characters. Types follow the source's:

| The source's | SQL Server's |
|---|---|
| `text`, `varchar(n)` | `nvarchar` (`max` past 4,000 characters) |
| `timestamptz` | `datetimeoffset` |
| `uuid` | `uniqueidentifier` |
| `bytea` | `varbinary(max)` |
| `boolean` | `bit` |
| `numeric` without precision | `decimal(38,18)` |
| JSON, arrays and types SQL Server has no match for (`interval`, `inet`, enums) | text |

A text key column is `nvarchar(450)` with a binary collation, so `abc` and `ABC` are two keys, as at the source. A table that existed before the pipeline keeps the collation of its key. If that collation ignores case or accents, and two source rows have keys that differ only in that way, the run stops as a configuration error, because one row would overwrite the other. The same happens when the table already holds the other spelling from an earlier run. If the source only changed how it spells the key, change the key in the table to match, or run a `FULL_LOAD` with `HARD_DELETE`.

**Identity columns**

- A table that existed before the pipeline can have an `IDENTITY` column as its key. Ferryman writes the source's values into it.
- An `IDENTITY` column that the source doesn't have is left to the database.
- If the pipeline copies an `IDENTITY` column that isn't part of the key, the run stops as a configuration error, because SQL Server never lets an update change one.

**How a run writes**

- Rows are loaded by bulk copy into a staging table and then merged. The bulk copy goes in copies of a few megabytes or more. Each copy uses a connection of its own to the same server, which signs in the same way.
- If a copy's connection drops, the copy is sent again.
- The staging table's columns have the destination table's own types. If a value doesn't fit its column's type, the run stops while the value is loaded, as a configuration error that names the column.
- The staging table is locked for the copy, so SQL Server logs the copy minimally where the database's recovery model allows it. That means simple or bulk-logged, so not on Azure SQL Database, which is always full.
- A pipeline can lock the whole destination table for its writes, with the **Lock** setting below.

**Lock** (chosen on the wizard's Route step, with the table, and changed later in the pipeline's edit form)

- **Automatic** (the default): SQL Server locks the rows that each write touches. Once one statement holds several thousand row locks, SQL Server tries to lock the whole table itself, so a large write usually ends up holding the table either way.
- **Whole table:** every statement that writes the table asks for a lock on all of it (`TABLOCK`), from the run's first write until that write commits. Until then, no other session can write the table. Other sessions can't read it either, unless the database has read committed snapshot on (Azure SQL Database has it on by default) or they read without locks.

Choose **Whole table** for a table that nothing else uses while it loads, when you want a load to wait for the table once and then hold it, instead of taking row locks beside other sessions. It does not make a write faster by itself. Merging 2,000,000 rows into an empty table, and 400,000 rows into 2,000,000, took the same time either way on a server with nothing else running, in the simple and the full recovery model.

A run that is already under way keeps the choice it started with. The staging table is the run's own and is always locked for its bulk copy, whatever you choose.

### Writing to Blob Storage

The Blob Storage destination writes a Delta table into a folder of a container. Any Delta reader can read the table, including this connector's source.

**The folder and the table**

- **Folder** names where the table goes, such as `sales/orders`. It takes letters, digits, `.`, `_` and `-`, and each folder starts with a letter or digit.
- The container comes from the connection, or you pick it per pipeline. Ferryman doesn't create it.
- Ferryman creates the table in an empty folder, or writes to a Delta table that is already there. It refuses a folder of other files, and a folder inside another Delta table.
- Ferryman adds columns that the source gains. Widening a column's type, or rebuilding a column, rewrites the whole table in one commit.

**Types**

Types follow the source's:

| The source's | Delta's |
|---|---|
| Integers, decimals, floats, booleans, dates and binary | Delta's own types |
| `timestamptz` | `timestamp` (UTC) |
| `timestamp` | `timestamp_ntz`, which needs a reader that supports Delta's reader version 3 |
| Text, `uuid`, `time`, JSON and arrays | strings |
| `numeric` without precision | `decimal(38,18)` |

Keys compare exactly: `abc`, `ABC` and `abc ` are three keys.

**How a run writes**

- Each run's write is one Delta commit, so a reader sees all of a run or none of it. If another writer commits to the table first, the run fails and is retried.
- Each run stages its rows on the worker's local disk, in its temp directory (`TMPDIR`), and removes them when it ends.
- You run `OPTIMIZE` and `VACUUM` yourself. Every run adds files, and `REPLACE` and rewrites leave the old files until a vacuum.

**Sign-in:** use a SAS token with Read, Add, Create, Write and List (and Delete, to drop the table with its pipeline), or an Azure [cloud credential](./cloud-sign-in.md) with Storage Blob Data Contributor.

### Writing to Snowflake

The Snowflake destination writes a table into a schema of a database. Ferryman creates the schema and the table if they are missing, adds columns that the source gains and widens a `NUMBER`'s precision. It can write into a table that already exists. You choose per pipeline whether names are written in upper snake case (`ORDER_ID`, Snowflake's own form) or as in the source.

**The connection**

- **Account** is the account identifier, `orgname-accountname`. Snowsight's account menu copies it. Ferryman connects to `<account>.snowflakecomputing.com`.
- Each run uploads its rows to the account's internal stage, which is cloud storage that Snowflake owns. On AWS it is an S3 host such as `sfc-…-customer-stage.s3.<region>.amazonaws.com`. The API and the workers need outbound HTTPS to both the account and the stage.
- The connection signs in with a key pair only. **User** is a service user (`TYPE = SERVICE`) with the public key set (`ALTER USER … SET RSA_PUBLIC_KEY = '…'`). **Private key** is the user's PKCS#8 private key in PEM, with **Private key passphrase** when the key is encrypted. A key pasted without its line breaks still works. Both are stored encrypted and never shown again.
- **Warehouse** runs the loads. Each run resumes the warehouse if it is suspended, and the warehouse's auto-suspend setting decides what the runs cost. The Catalog, the table lists and the wizard's checks read Snowflake's metadata (`SHOW`, `DESC`), which needs no warehouse.
- **Role** defaults to the user's own role. If the role can't use a database or warehouse, **Test** fails with a message that names it. The role needs:
  - `USAGE` on the warehouse and the database;
  - `CREATE SCHEMA` on the database, for Ferryman to create schemas. The role owns a schema that it creates;
  - on a schema that another role owns, `USAGE`, `CREATE TABLE` and `CREATE STAGE`, according to Snowflake's documentation (not tested here);
  - `OWNERSHIP` of a table that already exists, to add a column to it.
- The session runs in UTC whatever the account's time zone, so a `timestamptz` is stored and compared as one instant.

**Names** (chosen on the wizard's Route step, with the table, and fixed once the pipeline is created)

**Upper snake case** (the default) rewrites each name so that you can query every column without quotes:

| The source's name | Snowflake's |
|---|---|
| `orderId` | `ORDER_ID` |
| `HTTPServer` | `HTTP_SERVER` |
| `first name` | `FIRST_NAME` |
| `2fa` (a name starting with a digit gains an underscore) | `_2FA` |

- The default table name follows the same rule (`orderLines` becomes `ORDER_LINES`), but a table name that you type is used as typed.
- Ferryman's own columns are `_EXTRACTED_AT` and, where the pipeline writes them, `_DELETED_AT`, `_RUN_ID` and `_FIRST_SEEN_AT`.
- Two source columns that become one name (`orderId` and `order_id`) are refused, by pre-flight and by every run, as a configuration error that names both. Leave one out of the columns copied.
- A name with no upper snake case form is refused the same way. That is a name with a character outside ASCII (`prénom`), because an unquoted Snowflake name is ASCII, or a name made of nothing but separators. Choose **As in the source**, or leave the column out.

**As in the source** keeps every name exactly as the source has it, quoted (`"orderId"`). Ferryman's own columns keep the names they have on the other destinations: `_extracted_at` and, where the pipeline writes them, `_deleted_at`, `_run_id` and `_first_seen_at`.

Under either choice, names may be 255 characters.

**Types**

| The source's | Snowflake's |
|---|---|
| `smallint`, `integer`, `bigint` | `NUMBER(38,0)` |
| `numeric(p,s)` | `NUMBER(p,s)`, at most 38 digits with at most 37 after the point. A negative scale (`numeric(5,-2)`) becomes `NUMBER(7,0)`. With no declared precision it is `NUMBER(38,18)` (see [when the destination holds less than the source](#when-the-destination-holds-less-than-the-source)) |
| `real`, `double precision` | `FLOAT`, NaN and the infinities included |
| `boolean` | `BOOLEAN` |
| text of any length, `char`, enums, `interval`, `time with time zone` and anything else | `VARCHAR`, with no length |
| `uuid` | `VARCHAR(36)` |
| `date` | `DATE` |
| `timestamp` | `TIMESTAMP_NTZ(9)` |
| `timestamptz` | `TIMESTAMP_TZ(9)`, in UTC |
| `time` | `TIME(9)` |
| `json`, `jsonb`, arrays | `VARIANT`. Each number is written without an exponent, because Snowflake would store a number with one as a double |
| `bytea` | `BINARY` |

Every time type keeps nine fractional digits, so no digit is cut, including SQL Server's seven. Keys compare exactly: `abc`, `ABC` and `abc ` are three keys.

**The key and nullable columns**

- The table's primary key is declared but not enforced, as Snowflake declares every key. Ferryman's merge is what keeps one row per key, and another writer can still add a second row.
- The table's declared key can differ from the pipeline's key, when the table was made outside Ferryman or the pipeline's key changed. Ferryman then checks the table once for two rows with the same value of the pipeline's key. If it finds any, the run stops as a configuration error that says how many. If it finds none, the pipeline's key becomes the declared one, and the change is listed when it replaced another.
- Columns are nullable, except the key's columns and `_EXTRACTED_AT`. A NOT NULL that an earlier key left, or that someone made by hand, is dropped.

**How a run writes**

- Each run stages its rows in a temporary table and a temporary stage of its own session, then merges them into the table in one transaction.
- Rows wait on the worker's disk (its temp directory) until 64 MiB have gathered. Then they are uploaded (`PUT`). When the merge begins, they are copied into the staging table in one `COPY INTO`.
- Snowflake drops temporary objects when the session ends, so a run that dies leaves none behind in Snowflake. The next run's cleanup on that worker removes the files that the dead run left on the worker's disk.
- A run that is canceled between its statements (because its time limit passed or it lost its claim) rolls back rather than commits.
- Cancel stops the statement that a run is waiting in (`SYSTEM$CANCEL_ALL_QUERIES` on its session), and its transaction rolls back.
- Sessions opt out of Snowflake's DML error logging (`OPT_OUT_ERROR_LOGGING`). This way, on a table with `ERROR_LOGGING = TRUE`, a merge can't skip the rows it can't write and still succeed.
- When a column's type changes, `REBUILD` always keeps the old column and adds a new one ([below](#when-source-columns-change)). Snowflake converts a column in place only to a wider type of the same kind, and Ferryman already does that as a widening. Text has no length, so it never widens. Every integer is `NUMBER(38,0)`, so `integer` to `bigint` changes nothing.
- The Snowflake driver asks the cloud metadata services what it runs on, for its own telemetry. Ferryman turns that off by setting `SNOWFLAKE_DISABLE_PLATFORM_DETECTION=true` in the API's and workers' environment, unless it is already set.

### When source columns change

Before it reads, every run compares the source table with the destination table and changes the destination to fit:

| The source… | The destination |
|---|---|
| gains a column | gains it too, empty in the rows already there. |
| widens a column's type (`integer` to `bigint`, `varchar(20)` to `text`, more numeric precision, `real` to `double precision`) | widens the column. |
| narrows a column's type | keeps its wider column, which holds every new value. |
| loses a column | keeps it, empty in new rows. The pipeline's page lists it as no longer in the source. |
| changes a column's type any other way (`text` to `integer`, `date` to `timestamp`) | follows the pipeline's **If a column's type changes** setting, below. |

Each change is listed on the run that made it, in the run's details on the Runs page. It is also listed in the pipeline's schema history ([a pipeline's page](./using.md#pipelines)), which keeps the change after the run is deleted.

You set **If a column's type changes** per pipeline, on the wizard's Behavior step:

- **`STOP`** (the default): the run ends with a configuration error that names the column and both types. Every later run ends the same way, until you change the destination column by hand or change the setting.
- **`REBUILD`**: Ferryman changes the destination column itself, without losing a stored value. It does one of two things:
  1. **Converted in place.** If every stored value converts to the new type and back to itself unchanged (`integer` to `text`, `date` to `timestamp`), Ferryman converts the column. A `timestamp` that gains a time zone is read as UTC.
  2. **Otherwise kept.** Ferryman renames the column `<column>_before_<yyyymmdd>`, with its values, and adds a new `<column>` of the new type. The next run reads the whole source, whatever the read strategy: an `INCREMENTAL` pipeline reads from the beginning, and a `CDC` pipeline takes a new snapshot. That run fills the new column where it is empty, even under `APPEND`. Until that run succeeds, every run reads in full.

Some columns can't be rebuilt. The run is then refused, as under `STOP`:

- A primary-key column, on every destination.
- On PostgreSQL, a column that a view reads.
- On SQL Server, a column with a schema-bound view or a computed column on it. An ordinary view reads its columns by name, so it reads the new column and doesn't stop the run.
- A Delta table has no views, so the view refusal doesn't apply to it.

SQL Server has further rules:

- A primary-key column's type can't change at all, not even to widen. The run stops with a configuration error, and you have to change the column by hand.
- Widening a column that an index or a constraint uses stops the run the same way, except when it widens to a longer `nvarchar`.
- Under `REBUILD`, such a column is kept and a new one is added, rather than converted. Its index stays with the kept column.

On a Delta table, a widening or a rebuild rewrites the whole table in one commit that carries every change the run needs. The table's earlier files stay until a `VACUUM`. Its columns are nullable except the key's, whatever the source says.

### When the destination holds less than the source

Some source columns can't be written whole, because the destination's type holds less. Ferryman never writes such a column silently. Someone has to accept the loss first.

| The source column | Written to | What is lost |
|---|---|---|
| SQL Server `datetime2`, `datetimeoffset` or `time` with seven fractional digits (the default) | PostgreSQL or Blob Storage | The seventh digit. Both keep microseconds. A `time` on Blob Storage is a string of six digits at most, so a key already written stays the same key. The value is cut, never rounded. |
| `numeric` with no declared precision, or a scale past 38 (past 37 on Snowflake) | SQL Server, Blob Storage or Snowflake | Digits past the destination's scale (18 for an undeclared one, else 38, or 37 on Snowflake) are rounded half away from zero. |

**When you create a pipeline.** On the wizard's **Schedule & review** step, pre-flight lists each such column among the columns copied, with both types. You have to accept the loss with the switch under the list before you can use **Create pipeline**. The acceptance is saved with the pipeline, with your name and the time, and recorded in the audit log.

If the column is in the primary key, the list says so. In that case, two source rows that differ only in what is lost become one row at the destination, and one of them is lost.

**When you edit a pipeline.** The form checks the same thing. If a change to the key or to the columns copied makes a column lose data, the form lists the column, and you have to accept the loss before you can use **Save changes**.

**When a run finds a loss that nobody accepted.** This happens when the source column changed, or when the pipeline was created or edited through the API or the `ferryman` command without accepting the loss.

- The run ends as a configuration error before it writes anything.
- The pipeline's page lists the columns with **Accept data loss**, for a role that may edit pipelines. After someone accepts, the next run writes.
- Leaving the column out of the columns copied also lets the pipeline run.

An acceptance covers that column, that kind of loss, those two types and whether the column is in the key. If any of them changes, the column is listed again.

## What the options mean

A pipeline has a read strategy, a write mode and a delete handling. This section defines each value, says which combinations are allowed, and describes the columns that Ferryman adds to the destination table.

| Option | Values |
|---|---|
| Read strategy | `FULL_LOAD` reads the whole table. `INCREMENTAL` reads rows past a cursor column. `CDC` reads the change stream (Postgres), the binary log (MySQL and MariaDB) or the change data feed (a Delta table), and on its first run takes a snapshot of the rows already there. `CHANGE_TRACKING` (SQL Server) reads the rows changed since the last run from change tracking, and on its first run takes a snapshot too. |
| Write mode | `APPEND` inserts rows that are not there yet. `MERGE` inserts or updates. `REPLACE` truncates and reloads. |
| Delete handling | `IGNORE` leaves deletes alone. `HARD_DELETE` removes rows. `SOFT_DELETE` stamps `_deleted_at` instead. |

**Allowed combinations**

Some combinations assume a complete snapshot that a partial read can't give, so they are not allowed. The wizard hides them and the API refuses them:

- `REPLACE` requires `FULL_LOAD`.
- `HARD_DELETE` requires `FULL_LOAD`, `CDC` or `CHANGE_TRACKING`, never `INCREMENTAL`.
- `SOFT_DELETE` requires `FULL_LOAD`, `CDC` or `CHANGE_TRACKING`, with `MERGE`.
- `CDC` and `CHANGE_TRACKING` require `MERGE`.

**The key**

- Every pipeline needs a key, because writes are deduplicated on it. Ferryman offers the keys that the source table declares, and asks you to accept any other ([keys and views](#keys-and-views)).
- `CHANGE_TRACKING` takes the table's primary key, or some of its columns, as the pipeline's key, because change tracking reports a deleted row by that key alone.

When you change a pipeline's key, the next run gives the PostgreSQL or SQL Server destination table a unique key on the new key columns:

- The run drops the table's old primary key if that key could refuse rows that the new key allows, and the run's history says so.
- If something depends on the old primary key (a foreign key), the run stops with a configuration error instead, and you have to change the key by hand.
- On SQL Server, a text column that joins the key is changed to a key column's type and case-sensitive collation, the same as a new key column gets. If the column already holds values longer than 450 characters, the run stops.
- On PostgreSQL and on a Delta table, a row with no value in a key column always stops the run with a configuration error, because the row can't be told apart from others. The error names the column and never shows the row.
- On a Delta table, a column that leaves the key allows nulls again.

**The columns Ferryman adds**

Ferryman adds `_extracted_at` to every destination table. It records the read that last wrote the row, which is when the row was first copied or last found changed.

A pipeline with `SOFT_DELETE` also has `_deleted_at`. It is `NULL` for live rows, so filter on `_deleted_at IS NULL` downstream.

- Under `IGNORE` and `HARD_DELETE`, `_deleted_at` isn't added. A table that already has it, from a pipeline that soft-deleted before, keeps the column and the rows it marked. Nothing writes to it again until the pipeline soft-deletes.
- A source column named `_extracted_at` or `_deleted_at`, or starting with `_dr_`, is refused, whatever the delete strategy.

Two more columns record lineage. Each is added only for a pipeline that turns it on, on the wizard's Behavior step or in Edit:

- `_run_id` is the run that last inserted or changed the row. It is the id that the Runs page shows. A row that is read again unchanged keeps the run that wrote its values, and a soft-delete mark doesn't change it.
- `_first_seen_at` is when the row was first inserted. Changes, refills and soft-delete marks never move it, and a row that comes back after a soft delete keeps its first time. Under `REPLACE`, every run inserts the rows again, so it is that run's time.

Turning a lineage column on or off later has these effects:

- If you turn it on for a pipeline that has already run, the column is added on the next run, empty in the rows already there. A first time for those rows can't be recovered.
- If you turn it off, the column is kept, not dropped, and is no longer written. The pipeline's page says so, as it does for `_deleted_at` once a pipeline stops soft-deleting.
- A source column named `_run_id` or `_first_seen_at` is refused only while the pipeline writes that column.
- The table might already have a column of that name with another type, copied from the source before the lineage column was turned on. The run then stops with a configuration error that names the column. Rename or drop that column, or turn the lineage column off.
- On Snowflake, under upper snake case, the columns are `_RUN_ID` and `_FIRST_SEEN_AT`.

**Rows that are skipped**

Under `MERGE`, and for `CDC` and `CHANGE_TRACKING`, Ferryman doesn't write a row that it reads again when every copied value already matches the destination. The row keeps its `_extracted_at` and is not counted as updated. The run counts it as skipped.

A `CDC` or `CHANGE_TRACKING` run counts as skipped every change that it read and that wrote nothing:

- a row read again unchanged (above);
- a delete of a row the destination doesn't have, or a delete under `IGNORE`;
- a change that a later one for the same row replaced;
- a `TRUNCATE` itself, and every change read before it.

A run with nothing to insert, update or delete writes nothing. On Blob Storage, that means no Delta commit. Rows that the source no longer has are still deleted or marked. An `INCREMENTAL` run reads its last row again every time, so this is what most runs with nothing new do.

Values are compared like this:

- Text is compared exactly, including case and trailing spaces.
- Numbers are compared by value, so `1.0` and `1.00` are the same, and so are `0.0` and `-0.0`.
- On Postgres, two `jsonb` values whose numbers differ only in their scale (`{"a": 1.0}` and `{"a": 1.00}`) are the same too.

A row that changed only in one of those ways keeps the value that the destination already has.

**Soft deletes**

Under `SOFT_DELETE`, `_deleted_at` is set when the row was first found deleted, and cleared when the row comes back. Which rows are marked depends on the read:

- `FULL_LOAD` marks the rows that a run no longer finds.
- `CDC` and `CHANGE_TRACKING` mark the rows that the source deletes.
- A source `TRUNCATE` (Postgres or MySQL `CDC`) marks every row that isn't inserted again after it.
- A re-snapshot (a first run, a restart, a lost position) marks the rows that the source no longer has.

A delete for a row that the destination never had is skipped. Ferryman doesn't write it as a row holding only its key.

**An empty read of the whole table**

When a read of the whole table finds no rows under `REPLACE`, `HARD_DELETE` or `SOFT_DELETE`, a source problem is far likelier than an emptied table. The problem could be a revoked grant, a row-level security policy, or a view that came back empty. So the run fails, and is retried, while the destination still has rows that the run would remove or mark. Under `SOFT_DELETE`, those are the rows not already marked.

An empty destination, or one whose rows are all marked already, accepts the empty read, and the run succeeds. This rule covers a `FULL_LOAD` run, and a `CDC` or `CHANGE_TRACKING` run that reads the table whole again.

If the source really is empty and the run keeps failing, clear the destination table yourself. Under `SOFT_DELETE`, setting `_deleted_at` on its live rows does it and keeps their history. A source `TRUNCATE` that `CDC` reads is a change, not an empty read, and is applied.

## Postgres CDC prerequisites

On the source server, you need:

- `wal_level = logical` (changing it needs a restart).
- The `wal2json` output plugin installed, version 2.6 or later. Ferryman asks it for `numeric-data-types-as-string`, an option that version 2.5 refuses. Ubuntu 24.04's own package is 2.5, so install the package from the PostgreSQL project's repository (`apt.postgresql.org`) there.
- From Postgres 16.15, `wal2json` listed in `output_plugin_libraries`.
- A source user with the `REPLICATION` attribute. On Amazon RDS, make the user a member of the `rds_replication` role instead.
- A connection to the primary server. Ferryman can't read changes from a read replica.

The table has to be one whose changes the server logs in full:

- It isn't partitioned, and no other table inherits from it. The log records a change under the name of the table that holds the row, so none would name the parent. Read the parent with `FULL_LOAD` or `INCREMENTAL`, or give each partition its own `CDC` pipeline.
- The pipeline's primary key columns are in the table's replica identity, because a logged delete carries only those columns. By default, the replica identity is the table's primary key. A deferrable primary key doesn't count, and neither do an index's `INCLUDE` columns. `REPLICA IDENTITY FULL` covers every column.
- The pipeline copies no virtual generated column (Postgres 18), because the log holds no value for one. Leave the column out of the pipeline, or make it `STORED`.

The wizard shows this list when you pick CDC, and its pre-flight check verifies it against the live source.

## MySQL CDC prerequisites

On the source server (MySQL 8.0.14 or later, or MariaDB 10.5 or later), you need:

- The binary log on (`log_bin`), written by row: `binlog_format = ROW`.
- Whole rows in it, with their column names: `binlog_row_image = FULL` and `binlog_row_metadata = FULL`. MySQL's default for `binlog_row_metadata` is `MINIMAL`, and MariaDB's is `NO_LOG`, so set it:
  ```sql
  SET GLOBAL binlog_row_metadata = 'FULL'
  ```
  `SET GLOBAL` lasts until the server restarts. Put the setting in the server's configuration too (on MySQL, `SET PERSIST` does that).
- `binlog_row_value_options` left empty (MySQL). With `PARTIAL_JSON`, the log holds only part of a changed JSON document. A session can set it for itself, so a run that meets such an update fails as a configuration error.
- The binary log not compressed: `binlog_transaction_compression` (MySQL) and `log_bin_compress` (MariaDB) off. Ferryman can't read compressed changes. A session can turn MySQL's setting on for itself, which the check can't see. A run that meets a compressed change therefore fails as a configuration error and doesn't move past it.
- A source user that may read the log:
  ```sql
  GRANT REPLICATION SLAVE, REPLICATION CLIENT ON *.* TO 'ferryman'@'%'
  ```
- A table, not a view.
- No foreign key on the table that changes its rows by itself, which means `ON DELETE` or `ON UPDATE` with `CASCADE` or `SET NULL`. Before MySQL 9.6, and on MariaDB, the server doesn't write those changes to the binary log. Read such a table with `FULL_LOAD`, or make the foreign key `RESTRICT`.
- The binary log kept for longer than the pipeline's longest gap between runs (`binlog_expire_logs_seconds` on MySQL, and on MariaDB that or `expire_logs_days`).

The wizard shows this list when you pick CDC. Its pre-flight check verifies the settings and the grants against the live source, and every run checks them again. Ferryman changes nothing on the source.

How a pipeline reads:

- The first run notes where the binary log ends, reads the whole table, then reads the changes logged since that place. Later runs read from where the last one stopped.
- A run reads up to where the log ended when the run began, and stops there. On a busy server, it stops after 15 minutes of reading and the next run carries on.
- A run's place is a log file and a position in it, saved only at the end of a whole transaction. A transaction is read whole or not at all, and a transaction that was rolled back isn't read.
- A run reads the table whole again when its place is gone. That happens when the log file was purged, the log was reset, or the connection now reaches another server (a replica promoted in the old one's place). Under `HARD_DELETE` or `SOFT_DELETE`, the rows that the table no longer has are removed or marked at that point.
- An update that changes a row's key deletes the row under the old key and writes it under the new one. A `TRUNCATE` of the table is read as a truncate.
- Some statements replace the table's rows without logging them: renaming another table into its place, dropping and creating it again, and dropping, emptying or exchanging a partition. After one of these, the run reads the table whole again.
- Reading the log holds nothing on the server. There is no replication slot, and a pipeline that stops running doesn't keep log files from being purged.

Changes that fail a run as a configuration error:

- A change logged while `binlog_row_metadata` wasn't `FULL` names no columns, and a change logged while `binlog_row_image` wasn't `FULL` leaves columns out. A run that meets either one fails. Set the option, then restart the pipeline from the beginning.
- A change to a row that holds a zero date (`0000-00-00`, or a date with a zero month or day) fails the run, and the error names the column. Read such a table with `FULL_LOAD` or `INCREMENTAL`.
- A change to the table fails the run if it was made in an XA transaction, or by a session that logs statements (`binlog_format = STATEMENT`) whatever the server's setting. In both cases the log holds no rows that Ferryman can trust. Restart the pipeline from the beginning.

## Delta CDC prerequisites

On the Delta table in Blob Storage, you need:

- Its change data feed turned on: `delta.enableChangeDataFeed = true`.
- No deletion vectors. deltalake 1.6.6 crashes when it reads a deletion-vector delete's changes from a file of several row groups ([delta-io/delta-rs#4948](https://github.com/delta-io/delta-rs/issues/4948), fixed but not yet released). It also reports the wrong rows when a file with a deletion vector is removed or restored ([delta-io/delta-rs#4946](https://github.com/delta-io/delta-rs/issues/4946), open). Read such a table with `FULL_LOAD` (with `HARD_DELETE` for deletes) or `INCREMENTAL` until a release fixes both.
- No column mapping. deltalake can't read a column-mapped table's change data feed.

Pre-flight checks these, and every run checks them again. A table that turns deletion vectors on therefore fails its next run as a configuration error rather than reading wrong rows.

When a run can't read its changes, it reads the table whole. Under `HARD_DELETE`, it also deletes the rows that the table no longer has, as a Postgres CDC pipeline does when it re-snapshots. This happens when:

- there is no run yet;
- the feed was turned off for part of the range;
- the log or change files were vacuumed;
- the folder holds another Delta table than the one last read, because the table was deleted and written again.

A run holds the changes since the last run in memory, as Arrow, before it writes them.

## SQL Server change tracking prerequisites

On the source database, for `CHANGE_TRACKING`:

- Turn change tracking on for the database:
  ```sql
  ALTER DATABASE [app] SET CHANGE_TRACKING = ON (CHANGE_RETENTION = 7 DAYS, AUTO_CLEANUP = ON)
  ```
- Allow snapshot isolation on the database. Each run reads its changes in a snapshot transaction, as Microsoft recommends:
  ```sql
  ALTER DATABASE [app] SET ALLOW_SNAPSHOT_ISOLATION ON
  ```
- Give the table a primary key, and turn change tracking on for it:
  ```sql
  ALTER TABLE [dbo].[orders] ENABLE CHANGE_TRACKING
  ```
- Allow the source user to read the table's changes (besides `SELECT`):
  ```sql
  GRANT VIEW CHANGE TRACKING ON [dbo].[orders] TO [ferryman]
  ```

Ferryman never runs these statements itself. Turning change tracking on for a table needs `ALTER` on it, and takes a lock that blocks the table's readers and writers until it is done.

Pre-flight checks each prerequisite, and so does every run. If one is missing, the run stops as a configuration error whose message gives the statement to run, with the database, table and user filled in. You run the statements the same way on SQL Server, Azure SQL Database and Azure SQL Managed Instance.

How a pipeline reads:

- The first run reads the table whole and records change tracking's version.
- Each later run reads the rows changed after that version, in one snapshot transaction. It reads a row's current values for an insert or an update, and its key for a delete.
- A key that changed is read as a delete of the old key and an insert of the new one.

A run reads the table whole again when its version is no longer usable. Under `HARD_DELETE`, it also deletes the rows that the source no longer has, as a CDC pipeline does when it re-snapshots. This happens when the run's version is:

- older than what change tracking still keeps, because the pipeline was paused for longer than `CHANGE_RETENTION`, or change tracking was turned off and on for the table;
- newer than the database's version, because the database was restored from an older backup.

Keep `CHANGE_RETENTION` longer than the longest time that a pipeline might be paused or failing. A view can't be change-tracked, so read its table.
