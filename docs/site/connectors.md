# Connectors

## Sources

| Connector | Read strategies | Notes |
|---|---|---|
| PostgreSQL | `FULL_LOAD`, `INCREMENTAL`, `CDC` | CDC uses logical replication through the `wal2json` plugin, with one replication slot per pipeline. See [CDC prerequisites](#postgres-cdc-prerequisites). It signs in with a password or an Azure or AWS [cloud credential](./cloud-sign-in.md). |
| SQL Server / Azure SQL | `FULL_LOAD`, `INCREMENTAL`, `CHANGE_TRACKING` | `CHANGE_TRACKING` reads SQL Server's change tracking, which reports inserts, updates and deletes. It needs no CDC agent and no `sysadmin`. A `datetime2`, `datetimeoffset` or `time` keeps all seven of its fractional digits, as far as the destination can hold them (see [when the destination holds less than the source](#when-the-destination-holds-less-than-the-source)). See [SQL Server change tracking prerequisites](#sql-server-change-tracking-prerequisites). It signs in with SQL authentication over TLS, or with an Azure [cloud credential](./cloud-sign-in.md) (Microsoft Entra). It needs the Microsoft ODBC Driver 17 or 18 for SQL Server (the API and worker images include 18). A table with a primary key is read in pages (the connection's "Rows per query", 10,000 by default), so a long read holds no locks while rows are written. An `INCREMENTAL` run past its watermark is paged only when an index orders the table by the cursor and then the primary key. On a table clustered on its primary key, an index on the cursor alone is enough. Otherwise the run reads in one query. |
| MySQL / MariaDB | `FULL_LOAD`, `INCREMENTAL`, `CDC` | CDC reads the server's binary log, by file and position. See [MySQL CDC prerequisites](#mysql-cdc-prerequisites). It signs in with a user and password. It is a source only. See [Reading MySQL and MariaDB](#reading-mysql-and-mariadb). |
| Azure Blob Storage | `FULL_LOAD`, `INCREMENTAL`, `CDC` (Delta tables) | Reads a folder of CSV, Parquet, JSON Lines or JSON files, or a Delta table, from a container. It signs in with a SAS token, an Azure [cloud credential](./cloud-sign-in.md) or anonymously. See [Reading Blob Storage](#reading-blob-storage). |
| Amazon S3 | `FULL_LOAD`, `INCREMENTAL`, `CDC` (Delta tables) | Reads a folder of CSV, Parquet, JSON Lines or JSON files, or a Delta table, from a bucket. It signs in with an access key, an AWS [cloud credential](./cloud-sign-in.md) or anonymously. It is a source only. See [Reading Amazon S3](#reading-amazon-s3). |
| Azure Cosmos DB | `FULL_LOAD`, `INCREMENTAL`, `CDC` | Reads a container's documents through the NoSQL API. It signs in with an account key or an Azure [cloud credential](./cloud-sign-in.md). It is a source only. See [Reading Azure Cosmos DB](#reading-azure-cosmos-db). |

![The Azure Blob Storage connection form](./screenshots/connection-blob.png)

### Reading Blob Storage

**What it reads**

- The connector reads a folder of CSV, Parquet, JSON Lines or JSON files, or a Delta table, from a container. The files are `.csv`, `.parquet`, `.jsonl`/`.ndjson` with an object per line, and `.json` with one object per file (a `.json` file can be up to 64 MiB). Subfolders are included, and names starting `_` or `.` are skipped.
- A CSV or JSON Lines file can be gzip-compressed: name it with `.gz` after its extension (`.csv.gz`, `.jsonl.gz`, `.ndjson.gz`). It is read with the plain files of its format, in the same pipeline, and its row's `_file` is its whole name. A `.gz` file that isn't readable as gzip fails the run as a configuration error that names it.
- A blob in the archive tier can't be read. The run ends with an error that names it: rehydrate the blob to the hot or cool tier, or move it out of the folder.
- On an account with a hierarchical namespace (Data Lake Storage), a directory is never read as a file, even when it is named like one. Spark's output `2026-11.csv/part-0000.csv` is read as the file `part-0000.csv`.
- Each folder is a stream. `*` is the whole container: its top and every folder (for a dated layout such as `2026/05/04/`).
- When you read a folder that has a Delta table under it, the run reads the files around the table and leaves the table's files alone.
- In the wizard, **Folder** takes a path you type (`sales/2026`), or opens a list you can walk down. The list shows the top's folders first, then the folders of the one you choose. Ferryman asks Storage for each level only when you open it, so a container of any size lists quickly. Typing while the list is open narrows it to the names that start with what you typed. **Read …** takes the folder you are in, with every folder under it.

**The pipeline's file settings**

- The pipeline, not the connection, picks these settings:
  - The file format. It is prefilled with the one most of the folder's files have, and files of other formats are left out.
  - Which files to read, by name (**File names containing**). The match is case-sensitive and uses the file's own name. When a folder mixes kinds of file, use one pipeline per kind.
  - How many files one run of an `INCREMENTAL` read takes (**Files per run**), oldest first. The next run is queued at once and starts where the last one stopped, as with **Rows per run** ([backfilling in parts](./using.md#backfilling-a-large-table-in-parts)). Leave it blank, or set 0, for no limit. A full load reads every file, and a Delta table has no such setting.
  - For CSV, the delimiter (comma, semicolon, tab, pipe or another single character), whether the first row names the columns (otherwise they are `column_1`, `column_2`, …), the quote character (double, single or none) and the encoding (UTF-8, UTF-16, Latin-1 or Windows-1252).
- You can't change them once the pipeline exists, except **Find new files by** (below) and **Files per run**. To take a file limit off, set it to 0: a box left blank keeps the limit the pipeline has.
- Quoting is optional per field, but Ferryman reads it strictly. A field that opens with the quote character without being properly quoted (`'90s` under single quotes) fails the run as a configuration error that names the file and line. The run fails rather than merge rows.

**Sign-in:** use a SAS token (Read and List; an account SAS to read the change feed), an Azure [cloud credential](./cloud-sign-in.md) with Storage Blob Data Reader (its token is renewed during a long read), or anonymous access for a container whose public access level is Container.

**How a run reads**

- A run lists its folder in up to `FERRYMAN_BLOB_READ_CONCURRENCY` parts at once (8 by default; Storage's List Blobs `startFrom`). It fetches up to that many files at once, each over a kept-open connection, and takes the folder's rows in order, oldest file first.
- If a request can't connect, loses its connection, or gets one of Storage's busy or server errors (408, 429, 5xx), the run tries it up to five more times over about 30 seconds, or after Storage's `Retry-After`. A refusal (403, a missing container) fails at once.
- Every row gets `_file`, `_file_row` and `_file_modified_at`.

**`INCREMENTAL` and finding new files**

- `INCREMENTAL` follows `_file_modified_at` only. It reads the files changed since the last run. A changed file is read again whole. The newest files are read right away; a run doesn't hold them back for the next one.
  - Each run looks back 10 minutes before the newest file read so far, and skips the files it already read there, by name and ETag. This way a file that was listed late with an older time, or rewritten under its name, is still read.
  - When a late file is read, the files after it in those 10 minutes are read again with it, oldest first and by name within one time. If both files have a row, the newer file's value is the one kept.
  - A file whose time is more than 10 minutes behind one already read isn't read.
  - After a Restart or a refill, the files in those 10 minutes are read again. Rows are matched on the key, so nothing doubles.
- **Find new files by** sets how a run finds them. It is the one file setting you can change on an existing pipeline:
  - **Listing the folder** (the default) lists the whole folder every run.
  - **The account's change feed** reads the storage account's [blob change feed](https://learn.microsoft.com/azure/storage/blobs/storage-blob-change-feed) for the files created since the last run, then reads those files' current properties. A run lists nothing, so its cost depends on how many files are new, not on the folder's size.
- The feed must be on (the account's **Data protection**, **Enable blob change feed**). An account with a hierarchical namespace has no feed. The sign-in must also be able to read the feed's `$blobchangefeed` container. For that, use an account SAS with Read and List on the blob service, or Storage Blob Data Reader on the account or on that container. If the feed is off, the run fails as a configuration error that says so, and so does creating the pipeline.
- A file is found an hour or two after it lands, once the feed's published segments are 30 minutes past it.
- Some runs list the folder once instead: the first run, a run after a Restart, a refill, and a run whose saved position the feed no longer covers (because of its retention, or because the feed was turned on less than about two hours before).
- The feed finds only created and rewritten files. A file whose metadata or properties alone changed isn't read again, although a listing would read it.
- A `FULL_LOAD` always lists.

**Columns**

- When you set a pipeline up (the wizard's columns and its check before **Create**), Ferryman lists only the folder's first 5,000 names, by name. For a larger folder, the columns come from the 20 newest of those files, not the 20 newest of the folder, and the wizard says so. The first run reads the folder's newest files and adds any column they have. With **Columns: The whole object** the columns are already known, so setting up lists nothing.
- When you edit an `INCREMENTAL` pipeline, it takes the columns its last run saved. A full load reads them as a run does.
- An `INCREMENTAL` pipeline keeps its columns from run to run and adds what the folder's 20 newest files have. A file that doesn't fit them (an older file with a column the newer ones dropped, or a value its column's type can't hold) ends the run before that file. The run succeeds with the files before it, and the next run, queued at once, adds the column or widens the type and reads on. A widened type follows the pipeline's **Type changes** setting ([when the source's columns change](#when-source-columns-change)). A column list (**Columns copied**) leaves an extra column out instead. With **Append**, this holds only when the file's first row is the one that doesn't fit ([Limits](./limits.md)).
- A full load has no next run to carry on in, and neither has the full read that fills a rebuilt column. There, a file that doesn't fit the 20 newest fails the run as a configuration error ([Limits](./limits.md)).
- Columns and types come from the folder's 20 newest files:
  - CSV columns are text, and an empty field is read as NULL.
  - JSON Lines and JSON types follow the values (numbers exactly, nested values as `jsonb`). With **Columns: The whole object**, each object lands whole in one `jsonb` column, `payload`, whatever fields it has. Key it by `_file` for `.json`, and by `_file` and `_file_row` for JSON Lines.
  - Parquet files keep their own columns and types.
- The files have no primary key for Ferryman to take, so pick one. `_file` and `_file_row` together identify a row by its place.

**A Delta table**

- A folder with a `_delta_log` is read as the table, never as its Parquet files. A run reads the table's current rows, deletion vectors and column mapping included. The columns and types come from the table's schema, and `_delta_version` (the table version read) takes the place of the file columns. The wizard doesn't list the table's partition folders as folders to read.
- `INCREMENTAL` on a Delta table follows a column of the table, as on Postgres. You can use any integer, decimal, float, text, date or timestamp column (such as `updated_at`). Each run reads from the last run's highest value on (`>=`, or `>` under `APPEND`), plus the rows where the column is NULL. A run doesn't open files whose statistics rule out its range. It needs a column the table's writers keep up to date. Deletes reach the destination only under `FULL_LOAD` with `HARD_DELETE` or `SOFT_DELETE`.
- `CDC` reads a Delta table's change data feed. The first run reads the whole table and records its version. Each later run reads the changes after that version, deletes included. An update that changes a row's key removes the old key at the destination. See [Delta CDC prerequisites](#delta-cdc-prerequisites).

### Reading Amazon S3

A bucket's folders are read as Blob Storage's are: the same file formats and settings, the same columns added to every row, the same incremental reads and the same Delta tables. Everything under [Reading Blob Storage](#reading-blob-storage) applies, with a bucket where it says container. These are the differences:

- **Region.** The connection names the bucket's AWS region, and Ferryman reads from `s3.<region>.amazonaws.com`. A bucket in another region is refused with a message that says to change the region. One connection reads buckets of one region.
- **Sign-in.** One of three:
  - an IAM access key (its id and its secret) on the connection;
  - an AWS [cloud credential](./cloud-sign-in.md#amazon-s3), with or without a role;
  - nothing, for a bucket that allows anonymous reads. The connection must then name the bucket.
- **Permissions.** The key or role needs `s3:ListBucket` on the bucket and `s3:GetObject` on its objects. To choose a bucket per pipeline, with Bucket left blank on the connection, it also needs `s3:ListAllMyBuckets`.
- **Finding new files.** An `INCREMENTAL` run always lists the folder. S3 has no change feed, so the **Find new files by** setting isn't offered.
- **Archived objects.** An object in S3 Glacier Flexible Retrieval or Deep Archive, or one S3 Intelligent-Tiering has archived, can't be read. The run ends with an error that names it: restore the object, or move it out of the folder. Glacier Instant Retrieval reads as any other class.
- **Listing speed.** S3 lists 1,000 files per request, one request after another. A folder of several hundred thousand files takes minutes to list on every run.
- **Not supported:** writing to S3, S3-compatible services at other addresses (MinIO, Cloudflare R2), the AWS China and GovCloud regions, and a key taken from the worker's own environment or instance role.

### Reading Azure Cosmos DB

**What it reads**

- The connector reads a container of an account's NoSQL API (formerly the SQL API), from `<account>.documents.azure.com`. The connection names the account and, optionally, the database. Each container is a stream.
- To read Cosmos DB for PostgreSQL, use the PostgreSQL connector. Ferryman doesn't read the MongoDB, Cassandra, Gremlin and Table APIs.
- Every request goes to the account's own host. The client doesn't follow the account's regional endpoints, so a multi-region account is read from its primary one.

**Rows and the key**

- A row is a document: `_partition_key`, `id`, `_ts` (when it last changed, in seconds since 1970), then its properties. Cosmos DB's own `_rid`, `_self`, `_etag` and `_attachments` are left out.
- An `id` is unique only within its logical partition, so the key is `_partition_key` and `id` together. The wizard preselects both. In a container partitioned by `/id`, `id` alone is a key.
- `_partition_key` holds the document's values of the container's partition key paths, as a JSON array. It is `["eu"]` for `/region`, and `["t1",7]` for a hierarchical key `/tenant`, `/user`. A path the document doesn't have becomes `{}` (`[{}]`). A NUL in a value is kept as `\u0000`, so two different partition keys can't become one.
- A document with a property named `_partition_key` fails the run as a configuration error. Read that container with **Columns: The whole document**.

**Columns** (a pipeline setting, fixed once it exists)

- **One per property** (the default): you get a column for each top-level property of the container's 1,000 newest documents, typed from their values. Numbers are kept exactly (`bigint`, or `numeric` with a fraction). The other types are text, `boolean`, and `jsonb` for nested objects and arrays. Each run samples again, so a new property becomes a column. If a document has a property the sample doesn't have, or a value that doesn't fit its column's type, the run fails as a configuration error that names the document and property.
- **The whole document**: each document lands whole in one `jsonb` column, `payload`, whatever properties it has, beside `_partition_key`, `id` and `_ts`. Ferryman doesn't sample anything. Choose it for a container whose documents don't share their properties.

**Sign-in:** use the account's key (its read-only key is enough), or an Azure [cloud credential](./cloud-sign-in.md) with a Cosmos DB data-plane role (its token is renewed during a long read).

**How a run reads**

- `FULL_LOAD` reads every document. Deletes reach the destination with `HARD_DELETE`, `SOFT_DELETE` or `REPLACE`.
- `INCREMENTAL` follows `_ts` only. Under every write mode, each run reads the documents whose `_ts` is at or past the last run's highest. This is because `_ts` counts whole seconds, and a document can change later in that second. Rows are matched on the key, so the ones read again aren't doubled. Deletes don't reach the destination under `INCREMENTAL`.
- An `INCREMENTAL` run takes only documents changed at least a minute before the run began, by Cosmos DB's own clock. A query reads the container page by page with no snapshot. Without the wait, a document changed while a run pages through would be stamped behind what the run reads, and be missed. With the wait, that document is left for the next run. The newest minute's changes always wait for the next run.
- One read at a time goes through the container's physical partitions in turn, at most 1,000 documents a request. Cosmos DB charges request units for each request by what it returns. A `FULL_LOAD` of a large container costs about what reading every document does, so give the container the throughput it needs or schedule the read for a quiet time. The client waits out throttling (429) and retries it.
- A `CDC` run reads the change feed a physical partition at a request too: each request returns that partition's next changes. It is not a query that fans out, so it costs about what the changed documents do, plus one small request for each partition that had nothing new. Unlike the other reads, it reads several partitions at once.
- **Ranges read at once** (a pipeline setting, 1 to 16, default 4) is how many of the container's physical partitions a `CDC` run fetches from at the same time, each on a connection of its own. More reads a large container sooner and draws more request units a second, from that many partitions at once. The total is about the same. The worker holds a page of documents for each. Set it to 1 to read one partition after another. Rows reach the destination on one connection whatever the setting, so past the point where writing is the slower part, more readers add nothing. You can change it on an existing pipeline.
- The first `CDC` run finds the container's partitions and saves a place in the feed for each. A partition that Cosmos DB splits later is still read in full, from where its parent stopped, but its two halves share one reader and are read in turn. Restarting the pipeline from the beginning finds the partitions anew.
- **Documents per request** (a pipeline setting, 1 to 1,000, default 1,000) is the most documents one request reads, for every read that pipeline makes. Lower it for a container of large documents, or one with little throughput to spare: each request is then cheaper and smaller in the worker's memory, the read slower, and the total about the same. Unlike **Columns**, you can change it on an existing pipeline, and the next run uses it.
- A refusal (a wrong key, a role not yet granted, throttling past the client's retries) fails the run, and the run is retried. A database or container that isn't there is a configuration error.
- `CDC` reads the container's change feed, in its latest version mode, which every account has on: there is nothing to turn on. The first run reads every document from the container's beginning. Each later run reads only the documents created or changed since the last one, from the place in the feed that run saved, so there is no minute's wait and no second read twice. A document changed several times between runs arrives once, as it now is.
- The change feed never reports a delete. A document deleted in Cosmos DB stays in the destination, so a `CDC` pipeline takes only the delete handling `IGNORE`. To carry deletes, use `FULL_LOAD`, or have the application mark a document deleted instead of removing it.
- A `CDC` run stops when the feed has nothing more. In a container written faster than it can be read, each partition's reader stops once it has read up to the moment the run began, and the next run carries on from there.
- If the container is deleted and made again under the same name, the next `CDC` run reads the new one from its beginning. Rows the old container put in the destination stay.
- **Documents per run** (a pipeline setting, off by default) caps a `CDC` run. A run stops asking for documents once it has read that many, and the next run is queued at once and starts where it stopped, as with **Rows per run** ([backfilling in parts](./using.md#backfilling-a-large-table-in-parts)). Use it for a large container's first run, so that a lost connection costs one part and not the whole read.
  - A request already made is kept whole, so a run reads past the cap by less than one request for each of the **Ranges read at once**: with 1,000 documents a request and 4 ranges, up to 3,999 more.
  - The cap is one total for the run, shared by the ranges read at once, not a number for each partition. Each part begins with the partition after the ones the last part got to, so no partition waits behind the same busy ones run after run.
  - You can change it on an existing pipeline. To take the cap off, set it to 0: a box left blank keeps the cap the pipeline has.
  - It caps `CDC` only. A `FULL_LOAD` or `INCREMENTAL` pipeline is refused with it, and there is no **Rows per run** cap for a container: the wizard doesn't offer it.

**The container's size, with each run**

- A run's row on the pipeline's page (open it) shows what Cosmos DB said of the container when the run read it: its number of documents, its size, and, where the service gives them, each physical partition's documents and size and the size of that partition's largest partition key. A partition key is never named, since its values are your data.
- These come with the one request a run already makes for the container's partition key, so they add no request and no query. They are Cosmos DB's own estimates. The largest partition key's size comes from a sample, and Cosmos DB may leave out keys holding less than 1 GB.
- The same row says how many request units the run's own reads were charged: the sum of what Cosmos DB reported for each request, the sample that types the columns included. Use it to see what a change to **Documents per request** does.
- Ferryman doesn't count documents itself, and doesn't record the container's throughput. Each of those would cost a query or a second request.

### Reading MySQL and MariaDB

**What it reads**

- The connector reads the tables and views of one database of a MySQL or MariaDB server. Each table is a stream. The connection names the database, or leaves it empty for each pipeline to choose one. The server's own databases (`mysql`, `sys`, `information_schema`, `performance_schema`) aren't offered.
- It is tested against MySQL 8.4 and MariaDB 11.4. Services that speak MySQL's protocol (Amazon RDS and Aurora, Azure Database for MySQL, Cloud SQL) connect the same way, but none of them is in the tests.
- The wizard preselects the table's primary key, and a view's key is yours to pick and accept ([keys and views](#keys-and-views)).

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

**Sign-in:** use a user and password. **SSL mode** is `preferred` by default, which encrypts when the server offers it. `required` always encrypts. `verify-ca` also checks the server's certificate, and `verify-identity` its name too, against the certificate authorities the worker's and the API's hosts trust. `disabled` never encrypts. There is no cloud credential sign-in.

**How a run reads**

- `FULL_LOAD` reads the whole table in one query, streamed, so the worker never holds the table in memory.
- `INCREMENTAL` follows a cursor column, as on Postgres: each run reads from the last run's highest value on (`>=`, or `>` under `APPEND`), and the rows whose cursor is NULL.
- With **Rows per run**, each part reads in cursor order and then key order, with NULL cursors first. Give the table an index on the cursor column and then the key ([Limits](./limits.md)).
- `CDC` reads the binary log (below).
- A wrong password or a user the server doesn't know is a configuration error. A server that can't be reached fails the run, and the run is retried.

### Keys and views

PostgreSQL, SQL Server and MySQL say which columns identify a row: a table's primary key and its unique indexes. Ferryman reads them, and a pipeline's key is one of three kinds:

- **A key the table declares.** The wizard offers the primary key and every unique key whose columns all refuse `NULL`. Any of them can be the pipeline's key, and nothing more is asked.
- **Columns you pick on a view, or on a table with no key.** The database can't say they identify a row, so the key is **unverified**. You have to accept it before the pipeline can run.
- **Other columns on a table that has a key.** This is also unverified, and it sets aside what the database vouches for, so it needs the **Use other columns as a pipeline's key** permission (`pipelines:override_key`) as well. Admins hold it. A custom role can be given it.

An unverified key matters because the destination keeps one row per key. If two source rows share a key, one silently replaces the other. Ferryman guards against that in three ways:

- The pipeline records who accepted the key and when, and its page shows it. The acceptance covers those columns only: change the key and it has to be accepted again.
- Every run checks the rows it reads. Two rows with one key, or a row with no value in a key column, stop the run with a configuration error before anything reaches the destination table. The error names the key columns, never a row's values.
- `CDC` and `CHANGE_TRACKING` never take an unverified key, because the database reports a change by a key of its own.
- **Rows per run** isn't offered with an unverified key. A capped read carries on after the last key it read, so it would pass over a second row that shares that key.

The check sees one run's rows. A full load reads every row, so it finds every duplicate. An incremental run reads only the new rows, so a row that repeats a key copied by an earlier run still replaces the older one, as an update would.

A **view** is read like a table, with `FULL_LOAD` or `INCREMENTAL`, and each run reads it whole or from its cursor on: it can't be read in parts. Its key is always unverified, since a view declares none. An incremental read of a view costs what the view's query costs for each run, because the cursor column has no index of its own to use. PostgreSQL's materialized views aren't offered.

A run whose key nobody accepted (the source table lost its key after the pipeline was made) stops with a configuration error that says to accept the key in the pipeline's settings.

### What a connection's check asks

Before you save a connection, and when you test it, Ferryman asks each connector what its credentials may do. It creates nothing to find out.

| Connector | As a source | As a destination |
|---|---|---|
| PostgreSQL | usage of the schema, and that it may read its tables (`has_schema_privilege`, `has_table_privilege`) | usage of the schema and the right to create tables in it |
| SQL Server, Azure SQL | the right to read the schema's tables, or some columns of one (`HAS_PERMS_BY_NAME`) | `CREATE TABLE` in the database and `ALTER` on the schema, and `SELECT` and `INSERT` on the schema. A table made there belongs to the schema's owner. Without `UPDATE` or `DELETE` the check warns, and you decide whether to save. `UPDATE` is needed by a pipeline that merges or soft-deletes, and by any pipeline when a column is rebuilt for a changed type. `DELETE` is needed by a pipeline that hard-deletes. A pipeline that only appends and ignores deletes needs neither until a column is rebuilt |
| MySQL, MariaDB | that the database is there for the user. Which of its tables the user may read is not checked, because MySQL can only be asked by reading them | |
| Snowflake | | connecting checks the database and warehouse. What the role may create is not checked |
| Blob Storage | connecting lists the container | not checked, because Ferryman can't ask about writing without writing |
| Cosmos DB | connecting reads the database | |

A failure names the user and what it lacks, with the `GRANT` that gives it. SQL Server shows a user only the tables it holds some right on. A schema the user may read nothing in therefore looks empty to it, and the check reports it that way.

## Destinations

| Connector | Write modes | Delete handling | Notes |
|---|---|---|---|
| PostgreSQL | `APPEND`, `MERGE`, `REPLACE` | `IGNORE`, `HARD_DELETE`, `SOFT_DELETE` | Creates the table if it is missing, adds columns the source gains and widens compatible column types. It never drops columns. It can write into a table that already exists. Names are limited to Postgres's 63 bytes, so a longer source table name needs a destination table name of its own. Leave a source column with a longer name out of the columns copied. Otherwise the run stops as a configuration error naming it. It signs in with a password or an Azure or AWS [cloud credential](./cloud-sign-in.md). |
| SQL Server / Azure SQL | `APPEND`, `MERGE`, `REPLACE` | `IGNORE`, `HARD_DELETE`, `SOFT_DELETE` | Works with SQL Server 2016 or later, Azure SQL Database or Managed Instance, on a database at compatibility level 130 or later (the default from 2016). Creates the schema and the table if they are missing, adds and widens columns as on PostgreSQL, and can write into a table that already exists. Types follow the source's: `text` and `varchar(n)` become `nvarchar` (`max` past 4,000 characters), `timestamptz` becomes `datetimeoffset`, `uuid` becomes `uniqueidentifier`, `bytea` becomes `varbinary(max)`, `boolean` becomes `bit`, and a `numeric` without precision becomes `decimal(38,18)`. JSON, arrays and types SQL Server has no match for (`interval`, `inet`, enums) are stored as text. A text key column is `nvarchar(450)` with a binary collation, so `abc` and `ABC` are two keys, as at the source. Names may be 128 characters. Rows are loaded by bulk copy into a staging table, in copies of a few megabytes or more, each on a connection of its own to the same server that signs in the same way, and then merged. A copy whose connection drops is sent again. A pipeline can lock the whole table for its writes ([Writing to SQL Server](#writing-to-sql-server)). The staging table's columns have the table's own types, so a value that isn't one of its column's type stops the run as it is loaded, as a configuration error that names the column. With the staging table locked for the copy, SQL Server logs it minimally where the database's recovery model allows (simple or bulk-logged, so not on Azure SQL Database, which is always full). It needs `db_ddladmin`, `db_datareader` and `db_datawriter` on the database, and the Microsoft ODBC Driver 17 or 18 for SQL Server (the images include 18). It signs in with SQL authentication over TLS or an Azure [cloud credential](./cloud-sign-in.md). See [the limits](./limits.md). |
| Azure Blob Storage | `APPEND`, `MERGE`, `REPLACE` | `IGNORE`, `HARD_DELETE`, `SOFT_DELETE` | Writes a Delta table into a folder of a container (**Folder**, such as `sales/orders`: letters, digits, `.`, `_` and `-`, each folder starting with a letter or digit). Any Delta reader can read it, this connector's source included. The container comes from the connection, or you pick it per pipeline. Ferryman doesn't create it. Each run's write is one Delta commit, so a reader sees all of a run or none of it. If another writer commits to the table first, the run fails and is retried. Creates the table in an empty folder, or writes to a Delta table already there. A folder of other files, or one inside another Delta table, is refused. Adds columns the source gains. Widening a column's type, or rebuilding one, rewrites the whole table in one commit. Types follow the source's. Integers, decimals, floats, booleans, dates and binary are Delta's own. `timestamptz` is `timestamp` (UTC) and `timestamp` is `timestamp_ntz`, which needs a reader supporting Delta's reader version 3. Text, `uuid`, `time`, JSON and arrays are strings. A `numeric` without precision is `decimal(38,18)`. Keys compare exactly: `abc`, `ABC` and `abc ` are three keys. Each run stages its rows on the worker's local disk (its temp directory, `TMPDIR`) and removes them when it ends. It signs in with a SAS token (Read, Add, Create, Write and List, and Delete to drop the table with its pipeline) or an Azure [cloud credential](./cloud-sign-in.md) with Storage Blob Data Contributor. You run `OPTIMIZE` and `VACUUM` yourself. Every run adds files, and `REPLACE` and rewrites leave the old ones until a vacuum. See [the limits](./limits.md). |
| Snowflake | `APPEND`, `MERGE`, `REPLACE` | `IGNORE`, `HARD_DELETE`, `SOFT_DELETE` | Writes a table into a schema of a database, in upper snake case (`ORDER_ID`, Snowflake's own) or with the source's names. You choose per pipeline. Creates the schema and the table if they are missing, adds columns the source gains and widens a `NUMBER`'s precision. It can write into a table that already exists. It signs in with a key pair, as a service user. Each run resumes the connection's warehouse. See [Writing to Snowflake](#writing-to-snowflake) and [the limits](./limits.md). |

### Writing to SQL Server

**Lock** (chosen on the wizard's Route step, with the table, and changed later in the pipeline's edit form)

- **Automatic** (the default): SQL Server locks the rows each write touches. Once one statement holds several thousand of them it tries to lock the whole table itself, so a large write usually ends up holding the table either way.
- **Whole table:** every statement that writes the table asks for a lock on all of it (`TABLOCK`), from the run's first write until that write commits. Until then no other session can write the table. Other sessions can't read it either, unless the database has read committed snapshot on (Azure SQL Database has it on by default) or they read without locks.
- Choose **Whole table** for a table that nothing else uses while it loads, when you want a load to wait for the table once and then hold it, instead of taking row locks beside other sessions. It does not make a write faster by itself: merging 2,000,000 rows into an empty table and 400,000 into 2,000,000 took the same time either way on a server with nothing else running, in the simple and the full recovery model.
- A run already under way keeps the choice it started with. The staging table is the run's own and is always locked for its bulk copy, whatever you choose.

### Writing to Snowflake

**The connection**

- **Account** is the account identifier, `orgname-accountname` (Snowsight's account menu copies it). Ferryman connects to `<account>.snowflakecomputing.com`. Each run uploads its rows to the account's internal stage, which is cloud storage of Snowflake's (on AWS, an S3 host such as `sfc-…-customer-stage.s3.<region>.amazonaws.com`). The API and the workers need outbound HTTPS to both.
- The connection signs in with a key pair only. **User** is a service user (`TYPE = SERVICE`) with the public key set (`ALTER USER … SET RSA_PUBLIC_KEY = '…'`). **Private key** is its PKCS#8 private key in PEM, with **Private key passphrase** when the key is encrypted. A key pasted without its line breaks still works. Both are stored encrypted and never shown again.
- **Warehouse** runs the loads. Each run resumes it if it is suspended. Its auto-suspend setting decides what the runs cost. The Catalog, the table lists and the wizard's checks read Snowflake's metadata (`SHOW`, `DESC`), which needs no warehouse.
- **Role** defaults to the user's own. It needs `USAGE` on the warehouse and the database, and `CREATE SCHEMA` on the database for Ferryman to create schemas. The role owns a schema it creates. On a schema another role owns, Snowflake's documentation asks for `USAGE`, `CREATE TABLE` and `CREATE STAGE` on it (not tested here). Adding a column to a table that already exists needs that table's `OWNERSHIP`. If the role can't use a database or warehouse, **Test** fails with a message naming it.
- The session runs in UTC whatever the account's time zone, so a `timestamptz` is stored and compared as one instant.

**Names** (chosen on the wizard's Route step, with the table, and fixed once the pipeline is created)

- **Upper snake case** (the default): `orderId` becomes `ORDER_ID`, `HTTPServer` becomes `HTTP_SERVER`, `first name` becomes `FIRST_NAME`, and a name starting with a digit gains an underscore (`2fa` becomes `_2FA`). This way you can query every column without quotes. The default table name follows the same rule (`orderLines` becomes `ORDER_LINES`), but a table name you type is used as typed. Ferryman's own columns are `_EXTRACTED_AT` and, where the pipeline writes them, `_DELETED_AT`, `_RUN_ID` and `_FIRST_SEEN_AT`.
  - Two source columns that become one name (`orderId` and `order_id`) are refused, by pre-flight and by every run, as a configuration error naming both. Leave one out of the columns copied.
  - A name with no such form is refused the same way. That is a name with a character outside ASCII (`prénom`), since an unquoted Snowflake name is ASCII, or a name of nothing but separators. Choose **As in the source**, or leave the column out.
- **As in the source:** every name is kept exactly as the source has it, quoted (`"orderId"`). Ferryman's own columns keep the names they have on the other destinations: `_extracted_at`, and where the pipeline writes them `_deleted_at`, `_run_id` and `_first_seen_at`.
- Names may be 255 characters.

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

Every time keeps nine fractional digits, so none is cut (SQL Server's seven included). Keys compare exactly: `abc`, `ABC` and `abc ` are three keys.

The table's primary key is declared without being enforced, as Snowflake declares every key. Ferryman's merge is what keeps one row per key, and another writer can still add a second.

When a table's declared key isn't the pipeline's (a table made outside Ferryman, or after the pipeline's key changed), Ferryman checks the table once for two rows with one value of the key. If it finds any, the run stops as a configuration error saying how many. If it finds none, the pipeline's key becomes the declared one, and the change is listed when it replaced another.

Columns are nullable, except the key's and `_EXTRACTED_AT`. A NOT NULL left by an earlier key, or made by hand, is dropped.

**How a run writes**

- Each run stages its rows in a temporary table and a temporary stage of its own session, then merges them into the table in one transaction. Rows wait on the worker's disk (its temp directory) until 64 MiB have gathered. Then they are uploaded (`PUT`), and they are copied into the staging table in one `COPY INTO` when the merge begins.
- Snowflake drops temporary objects when the session ends, so a run that dies leaves none behind in Snowflake. The next run's cleanup on that worker removes the files it left on the worker's disk. A run canceled between its statements (its time limit passed, or its claim lost) rolls back rather than commit.
- Sessions opt out of Snowflake's DML error logging (`OPT_OUT_ERROR_LOGGING`). This way, on a table with `ERROR_LOGGING = TRUE`, a merge can't skip the rows it can't write and still succeed.
- Cancel stops the statement a run is waiting in (`SYSTEM$CANCEL_ALL_QUERIES` on its session), and its transaction rolls back.
- On a column whose type changes, `REBUILD` always keeps the old column and adds a new one ([below](#when-source-columns-change)). This is because Snowflake converts a column in place only to a wider type of the same kind, and Ferryman does that as a widening. Text has no length, so it never widens. Every integer is `NUMBER(38,0)`, so `integer` to `bigint` changes nothing.
- The Snowflake driver asks the cloud metadata services what it runs on, for its own telemetry. Ferryman turns that off by setting `SNOWFLAKE_DISABLE_PLATFORM_DETECTION=true` in the API's and workers' environment, unless it is already set.

### When source columns change

Before it reads, every run compares the source table with the destination table, and changes the destination to fit:

| The source… | The destination |
|---|---|
| gains a column | gains it too, empty in the rows already there. |
| widens a column's type (`integer` to `bigint`, `varchar(20)` to `text`, more numeric precision, `real` to `double precision`) | widens the column. |
| narrows a column's type | keeps its wider column, which holds every new value. |
| loses a column | keeps it, empty in new rows. The pipeline's page lists it as no longer in the source. |
| changes a column's type any other way (`text` to `integer`, `date` to `timestamp`) | follows the pipeline's **If a column's type changes** setting, below. |

Each change is listed on the run that made it and in the pipeline's schema history ([a pipeline's page](./using.md#pipelines)), which keeps it after the run is deleted.

You set **If a column's type changes** per pipeline, on the wizard's Behavior step:

- **`STOP`** (the default): the run ends with a configuration error naming the column and both types. So does every later run, until you change the destination column by hand or change the setting.
- **`REBUILD`**: Ferryman changes the destination column itself, without losing a stored value:
  1. **Converted in place** when every stored value converts to the new type and back to itself unchanged (`integer` to `text`, `date` to `timestamp`). A `timestamp` that gains a time zone is read as UTC.
  2. **Otherwise kept:** Ferryman renames the column `<column>_before_<yyyymmdd>`, with its values, and adds a new `<column>` of the new type. The next run reads the whole source, whatever the read strategy (an `INCREMENTAL` pipeline from the beginning, a `CDC` pipeline from a new snapshot), and fills the new column where it is empty, `APPEND` included. Until that run succeeds, every run reads in full.

  A rebuild is refused, as under `STOP`, for a primary-key column. On PostgreSQL it is also refused for a column that a view reads. On SQL Server a view reads its columns by name, so it reads the new column. There, only a schema-bound view or a computed column on the column stops the run. A Delta table has no views, so that refusal doesn't apply to it.

On SQL Server, a primary-key column's type can't change at all, not even to widen. The run stops with a configuration error, and you have to change the column by hand. Widening a column that an index or a constraint uses stops the run the same way, except to a longer `nvarchar`. Under `REBUILD`, such a column is kept and a new one is added, rather than converted, and its index stays with the kept column.

On a Delta table, a widening or a rebuild rewrites the whole table in one commit that carries every change the run needs. The table's earlier files stay until a `VACUUM`. Its columns are nullable except the key's, whatever the source says.

Each run lists what it changed in the destination table in its details on the Runs page.

### When the destination holds less than the source

Some source columns can't be written whole, because the destination's type holds less:

| The source column | Written to | What is lost |
|---|---|---|
| SQL Server `datetime2`, `datetimeoffset` or `time` with seven fractional digits (the default) | PostgreSQL or Blob Storage | The seventh digit. Both keep microseconds. A `time` on Blob Storage is a string of six digits at most, so a key already written stays the same key. The value is cut, never rounded. |
| `numeric` with no declared precision, or a scale past 38 (past 37 on Snowflake) | SQL Server, Blob Storage or Snowflake | Digits past the destination's scale (18 for an undeclared one, else 38, or 37 on Snowflake) are rounded half away from zero. |

On the wizard's **Schedule & review** step, pre-flight lists each such column among those copied, with both types. You have to accept the loss with the switch under the list before you can use **Create pipeline**. The acceptance is saved with the pipeline, with your name and the time, and recorded in the audit log. When the column is in the primary key, the list says so. In that case, two source rows that differ only in what is lost become one row at the destination, and one of them is lost.

When you edit a pipeline, the form checks the same thing. If a change to the key or to the columns copied makes a column lose data, the form lists it and you have to accept it before you can use **Save changes**.

A run can find a loss nobody accepted: the source column changed, or the pipeline was made or edited through the API or the `ferryman` command without accepting it. The run ends as a configuration error before it writes anything, and the pipeline's page lists the columns with **Accept data loss**, for a role that may edit pipelines. The next run after that writes. Leaving the column out of the columns copied also lets the pipeline run. An acceptance covers that column, that kind of loss, those two types and whether the column is in the key. A change to any of them is listed again.

## What the options mean

| Option | Values |
|---|---|
| Read strategy | `FULL_LOAD` reads the whole table. `INCREMENTAL` reads rows past a cursor column. `CDC` reads the change stream (Postgres), the binary log (MySQL and MariaDB) or the change data feed (a Delta table), and on its first run takes a snapshot of the rows already there. `CHANGE_TRACKING` (SQL Server) reads the rows changed since the last run from change tracking, and on its first run takes a snapshot too. |
| Write mode | `APPEND` inserts rows that are not there yet. `MERGE` inserts or updates. `REPLACE` truncates and reloads. |
| Delete handling | `IGNORE` leaves deletes alone. `HARD_DELETE` removes rows. `SOFT_DELETE` stamps `_deleted_at` instead. |

Some combinations assume a complete snapshot that a partial read can't give, so they are not allowed. The wizard hides them and the API refuses them:

- `REPLACE` requires `FULL_LOAD`.
- `HARD_DELETE` requires `FULL_LOAD`, `CDC` or `CHANGE_TRACKING`, never `INCREMENTAL`.
- `SOFT_DELETE` requires `FULL_LOAD`, `CDC` or `CHANGE_TRACKING`, with `MERGE`.
- `CDC` and `CHANGE_TRACKING` require `MERGE`.
- `CHANGE_TRACKING` takes the table's primary key, or some of its columns, as the pipeline's key. This is because change tracking reports a deleted row by that key alone.
- Every pipeline needs a key, because writes are deduplicated on it. Ferryman offers the keys the source table declares, and asks you to accept any other ([keys and views](#keys-and-views)).
- When you change a pipeline's key, the next run gives the PostgreSQL or SQL Server destination table a unique key on the new key columns. It drops the table's old primary key if that could refuse rows the new key allows, and the run's history says so. If something depends on the old primary key (a foreign key), the run stops with a configuration error instead, and you have to change the key by hand.
  - On SQL Server, a text column that joins the key is changed to a key column's type and case-sensitive collation, the same as a new key column gets. If it already holds values longer than 450 characters, the run stops.
  - On PostgreSQL, once the old primary key is gone, a row with no value in a key column stops the run with a configuration error. Otherwise it would be added again on every run.
  - On a Delta table, such a row always stops the run. A column that leaves the key allows nulls again.

Ferryman adds `_extracted_at` to every destination table. It records the read that last wrote the row, which is when the row was first copied or last found changed. A pipeline with `SOFT_DELETE` also has `_deleted_at`, which is `NULL` for live rows, so filter on `_deleted_at IS NULL` downstream.

Under `IGNORE` and `HARD_DELETE`, `_deleted_at` isn't added. A table that already has it (from a pipeline that soft-deleted before) keeps it and the rows it marked, and nothing writes to it again until the pipeline soft-deletes. A source column named `_extracted_at` or `_deleted_at`, or starting with `_dr_`, is refused, whatever the delete strategy.

Two more columns record lineage. Each is added only for a pipeline that turns it on (the wizard's Behavior step, or Edit):

- `_run_id`: the run that last inserted or changed the row. It is the id the Runs page shows. A row read again unchanged keeps the run that wrote its values, and a soft-delete mark doesn't change it.
- `_first_seen_at`: when the row was first inserted. Changes, refills and soft-delete marks never move it, and a row that comes back after a soft delete keeps its first time. Under `REPLACE` every run inserts the rows again, so it is that run's time.

If you turn a lineage column on for a pipeline that has already run, it is added on the next run, empty in the rows already there. A first time for those rows can't be recovered. If you turn it off, the column is kept, not dropped, and is no longer written. The pipeline's page says so, as it does for `_deleted_at` once a pipeline stops soft-deleting.

A source column named `_run_id` or `_first_seen_at` is refused only while the pipeline writes that column. If the table already has a column of that name with another type (one copied from the source before the lineage column was turned on), the run stops with a configuration error naming it. Rename or drop that column, or turn the lineage column off. On Snowflake, under upper snake case, they are `_RUN_ID` and `_FIRST_SEEN_AT`.

Under `MERGE`, and for `CDC` and `CHANGE_TRACKING`, Ferryman doesn't write a row that it reads again with every copied value as the destination already has it. The row keeps its `_extracted_at` and is not counted as updated. The run counts it as skipped.

A `CDC` or `CHANGE_TRACKING` run counts as skipped every change it read that wrote nothing:

- a row read again unchanged (above);
- a delete of a row the destination doesn't have, or a delete under `IGNORE`;
- a change that a later one for the same row replaced;
- a `TRUNCATE` itself, and every change read before it.

A run with nothing to insert, update or delete writes nothing (on Blob Storage, no Delta commit). Rows the source no longer has are still deleted or marked. An `INCREMENTAL` run reads its last row again every time, so this is what most runs with nothing new do.

Text is compared exactly, case and trailing spaces included. Numbers are compared by value, so `1.0` and `1.00` are the same, and so are `0.0` and `-0.0`. On Postgres, so are two `jsonb` values whose numbers differ only in their scale (`{"a": 1.0}` and `{"a": 1.00}`). A row changed only in one of those ways keeps the value the destination already has.

Under `SOFT_DELETE`, `_deleted_at` is set when the row was first found deleted, and cleared when the row comes back. `FULL_LOAD` marks the rows a run no longer finds. `CDC` and `CHANGE_TRACKING` mark the rows the source deletes. A source `TRUNCATE` (Postgres or MySQL `CDC`) marks every row not inserted again after it. A re-snapshot (a first run, a restart, a lost position) marks the rows the source no longer has. A delete for a row the destination never had is skipped. Ferryman doesn't write it as a row holding only its key.

When a read of the whole table finds no rows under `REPLACE`, `HARD_DELETE` or `SOFT_DELETE`, a source problem (a revoked grant, a row-level security policy, a view that came back empty) is far likelier than an emptied table. So the run fails, and is retried, while the destination still has rows it would remove or mark. Under `SOFT_DELETE` those are the rows not already marked. An empty destination, or one whose rows are all marked already, accepts the empty read, and the run succeeds. This covers a `FULL_LOAD` run and a `CDC` or `CHANGE_TRACKING` run that reads the table whole again.

If the source really is empty and the run keeps failing, clear the destination table yourself (under `SOFT_DELETE`, setting `_deleted_at` on its live rows does it and keeps their history). A source `TRUNCATE` that `CDC` reads is a change, not an empty read, and is applied.

## Postgres CDC prerequisites

On the source server, you need:

- `wal_level = logical` (changing it needs a restart).
- The `wal2json` output plugin installed.
- From Postgres 16.15, `wal2json` listed in `output_plugin_libraries`.
- A source user with the `REPLICATION` attribute.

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
- The binary log not compressed: `binlog_transaction_compression` (MySQL) and `log_bin_compress` (MariaDB) off. Ferryman can't read compressed changes. A session can turn MySQL's on for itself, which the check can't see, so a run that meets a compressed change fails as a configuration error and doesn't move past it.
- A source user that may read the log:
  ```sql
  GRANT REPLICATION SLAVE, REPLICATION CLIENT ON *.* TO 'ferryman'@'%'
  ```
- A table, not a view.
- The binary log kept for longer than the pipeline's longest gap between runs (`binlog_expire_logs_seconds` on MySQL, and on MariaDB that or `expire_logs_days`).

The wizard shows this list when you pick CDC. Its pre-flight check verifies the settings and the grants against the live source, and every run checks them again. Ferryman changes nothing on the source.

How a pipeline reads:

- Its first run notes where the binary log ends, reads the whole table, then reads the changes logged since that place. Later runs read from where the last one stopped.
- A run reads up to where the log ended when the run began, and stops there. On a busy server it stops after 15 minutes of reading and the next run carries on.
- A run's place is a log file and a position in it, saved only at the end of a whole transaction. A transaction is read whole or not at all, and one rolled back isn't read.
- A run reads the table whole again when its place is gone: the log file was purged or the log was reset, or the connection now reaches another server (a replica promoted in the old one's place). Under `HARD_DELETE` or `SOFT_DELETE`, the rows the table no longer has are removed or marked then.
- An update that changes a row's key deletes the row under the old key and writes it under the new one. A `TRUNCATE` of the table is read as one.
- A change logged while `binlog_row_metadata` wasn't `FULL` names no columns, and one logged while `binlog_row_image` wasn't `FULL` leaves columns out. A run that meets either fails as a configuration error. Set it, then restart the pipeline from the beginning.
- A change to a row that holds a zero date (`0000-00-00`, or a date with a zero month or day) fails the run as a configuration error naming the column. Read such a table with `FULL_LOAD` or `INCREMENTAL`.
- A change to the table made in an XA transaction, or by a session that logs statements (`binlog_format = STATEMENT`) whatever the server's setting, fails the run as a configuration error: the log holds no rows Ferryman can trust for either. Restart the pipeline from the beginning.
- Reading the log holds nothing on the server: there is no replication slot, and a pipeline that stops running doesn't keep log files from being purged.

## Delta CDC prerequisites

On the Delta table in Blob Storage, you need:

- Its change data feed turned on: `delta.enableChangeDataFeed = true`.
- No deletion vectors. deltalake 1.6.6 crashes when it reads a deletion-vector delete's changes from a file of several row groups ([delta-io/delta-rs#4948](https://github.com/delta-io/delta-rs/issues/4948), fixed but not yet released). It also reports the wrong rows when a file with a deletion vector is removed or restored ([delta-io/delta-rs#4946](https://github.com/delta-io/delta-rs/issues/4946), open). Read such a table with `FULL_LOAD` (with `HARD_DELETE` for deletes) or `INCREMENTAL` until a release fixes both.
- No column mapping. deltalake can't read a column-mapped table's change data feed.

Pre-flight checks these, and every run checks them again. A table that turns deletion vectors on therefore fails its next run as a configuration error rather than reading wrong rows.

When a run can't read its changes, it reads the table whole and, under `HARD_DELETE`, deletes the rows the table no longer has, as a Postgres CDC pipeline re-snapshots. This happens when there is no run yet, when the feed was turned off for part of the range, when the log or change files were vacuumed, or when the table was replaced by one with fewer versions.

A run holds the changes since the last one in memory, as Arrow, before writing them.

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

Ferryman never runs these itself. Turning change tracking on for a table needs `ALTER` on it, and takes a lock that blocks the table's readers and writers until it is done. Pre-flight checks each one, and so does every run. If one is missing, the run stops as a configuration error whose message gives the statement to run, with the database, table and user filled in. You run the statements the same way on SQL Server, Azure SQL Database and Azure SQL Managed Instance.

The first run reads the table whole and records change tracking's version. Each later run reads the rows changed after it, in one snapshot transaction. It reads a row's current values for an insert or an update, and its key for a delete. A key that changed is read as a delete of the old key and an insert of the new one.

A run can find its version older than what change tracking still keeps (the pipeline was paused for longer than `CHANGE_RETENTION`, or change tracking was turned off and on for the table), or newer than the database's (the database was restored from an older backup). It then reads the table whole again and, under `HARD_DELETE`, deletes the rows the source no longer has, as a CDC pipeline re-snapshots. Keep `CHANGE_RETENTION` longer than the longest a pipeline might be paused or failing. A view can't be change-tracked, so read its table.
