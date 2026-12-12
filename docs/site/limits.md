# Known limits

What Ferryman doesn't do, and where it behaves in a way you might not expect. Each section starts with the limits most people meet.

## Reading

### Incremental reads

- An `INCREMENTAL` run reads only committed rows past its watermark. A row committed after a run, with a cursor value below that run's watermark, is never read. This happens with a long transaction, or when `updated_at` is set when the transaction starts. Under `APPEND`, a later row with exactly the watermark's value is missed too.
- When that matters, use a cursor set at commit, `FULL_LOAD` or `CDC`. To read rows that were missed, use **Restart from…** with a run before the gap.

### Rows per run

- Each part reads in cursor order and then key order, from where the last one stopped. Without an index on the cursor column and then the key, each part scans and sorts the rest of the table: a 100-million-row backfill in parts of one million reads the table about 50 times in all. For a SQL Server source, the worker logs a warning when it finds no such index.
- Rows with a NULL cursor come last on PostgreSQL and first on SQL Server and MySQL. Every run reads them, so a table with many of them backfills those rows on every run.
- A folder of files stops at the end of the file that reaches the cap, so a run reads past the cap by up to one file. **Files per run** caps a run by files instead, or as well.
- A Delta table and a Cosmos DB container can't be read in parts by **Rows per run**. Neither can a view, or a table read with an [unverified key](./connectors.md#keys-and-views). A Cosmos DB container's `CDC` read has a cap of its own, **Documents per run** ([Reading Azure Cosmos DB](./connectors.md#reading-azure-cosmos-db)); its `INCREMENTAL` read has none.
- If the rows left to read are an exact multiple of the cap, the backfill's last run reads nothing.
- A run that fills a rebuilt column ([when the source's columns change](./connectors.md#when-source-columns-change)) reads the whole table, uncapped.

### Keys and views

- The check for two rows with one key ([keys and views](./connectors.md#keys-and-views)) covers the rows one run reads. An incremental run doesn't compare its rows with the ones earlier runs copied.
- Only PostgreSQL, SQL Server and MySQL declare keys for Ferryman to check yours against. On files, Cosmos DB and Delta tables, a key is taken as you pick it.
- A unique key with a column that allows `NULL` isn't offered, because the database lets two rows with `NULL` in it stand side by side. A declared key with such a column added beside it is unverified too.
- PostgreSQL's materialized views aren't listed. A SQL Server indexed view is read as any view, and its unique index isn't offered as a key.
- The many-tables wizard takes each table's primary key, never another unique key, and leaves out views and tables with no primary key.

### Restart from…

- It never empties the destination. Rows the source deleted stay, except after a `CDC` or `CHANGE_TRACKING` re-snapshot with `HARD_DELETE`.
- It can't rewind a `CDC` or `CHANGE_TRACKING` pipeline to an earlier position, only re-snapshot it.
- It offers the watermarks of the 20 latest successful runs that history retention kept and that used the current cursor column, and none from before the connection last moved. You can't type a value.

## Sources

### Folders of files (Blob Storage and Amazon S3)

- **A file that doesn't fit the folder's columns.** Columns and types come from the folder's 20 newest files ([Reading Blob Storage](./connectors.md#reading-blob-storage)). An older file with a column they lack, or a value its column's type can't hold, is handled by how the pipeline reads:
  - `INCREMENTAL` with **Merge** ends the run before that file, widens its columns and reads on in the next run. A folder whose files changed shape many times takes that many more runs.
  - `FULL_LOAD`, and the full read that fills a rebuilt column, fail as a configuration error that names the file and row. Read the folder with `INCREMENTAL`, or rewrite or move the file.
  - `INCREMENTAL` with **Append** fails the same way unless the row that doesn't fit is the file's first. Append never replaces a row, so a file can't be read again from its start. Use **Merge** for such a folder.
- With **Append**, a key that two files hold keeps the row written first. Files read in one run give the newer file's row; files read in two runs give the older file's. Use **Merge** when a later file can hold a key again.
- Deleting rows from a file, or deleting a file, doesn't delete rows from the destination. The exception is `FULL_LOAD` with `HARD_DELETE`, `SOFT_DELETE` or `REPLACE`.
- A column the pipeline once had stays after every file that had it is gone, until the pipeline is restarted from the beginning.
- Gzip is the only compression read, only for CSV and JSON Lines, and only by a name ending in `.gz`. A `.json.gz`, a `.zip` or any other compression (`.bz2`, `.zst`) is skipped without an error, like any file that isn't data. A gzip file named `.csv`, or stored plain with a `Content-Encoding` of gzip, fails as unreadable CSV. Parquet's own compression is read.
- The worker holds a Parquet file's largest row group in memory, and up to 64 MiB of files fetched ahead.
- The wizard's folder picker lists one level at a time, up to 5,000 folders and files. Past that it says so, and you can type the start of a name. It offers every folder, whether or not a pipeline can read what it holds.
- Setting a pipeline up samples the folder's first 5,000 names. A column that only newer files have shows up at the first run, not in the wizard, and a key picked from the sample that those files lack fails the first run.

### Blob Storage

- A run lists the whole folder once, however few of its files are new, and a folder of hundreds of thousands of files spends minutes on that. The run lists in parts at once, which helps most when names spread (dated folders, random ids) and least when they all share a long start.
- **Find new files by: The account's change feed** avoids the listing, at a cost. A file is found an hour or two after it lands, and a run reads the records of every container's changes in the account for its window. A pipeline whose feed can't reach its last place lists the folder again.
- A cloud credential's token is renewed during a folder's read, but not during a Delta table's. A Delta read longer than the token's life (about an hour) fails and is retried.

### Amazon S3

- It reads from `s3.<region>.amazonaws.com` only: no S3-compatible service at another address, and no China or GovCloud region.
- It has no change feed, and lists a folder 1,000 files per request.
- A Delta table whose folder has a space or a `%` in its name can't be read, and the pipeline is refused with a message that says so. A folder of files with such a name is read as any other.

### MySQL and MariaDB

- `CDC` needs `binlog_row_metadata = FULL`, which neither server sets by default and which MySQL before 8.0.14 and MariaDB before 10.5 don't have. Read those with `FULL_LOAD` or `INCREMENTAL`.
- `CDC` follows the binary log by file and position, not by GTID, and nothing holds the log for a pipeline. After a failover, or when the server purges a file a pipeline hasn't read (a pause longer than the log's retention), the next run reads the whole table again.
- Each `CDC` pipeline reads the whole log from its place and keeps its own table's changes. Ten pipelines on one server read the log ten times.
- `CDC` stops as a configuration error on a compressed binary log (`binlog_transaction_compression`, `log_bin_compress`), a change whose row holds a zero date, an XA transaction or a statement-logged change. After the last two, the pipeline has to be restarted from the beginning. A statement is matched by the table's name appearing in it, so one on a same-named table of another database stops the run too.
- A `CDC` snapshot isn't one consistent read: rows changed while it runs are corrected by the changes read after it, in the same run.
- A JSON document read by `CDC` is written again from the log's binary form, so its text can differ from a query's (key order, spacing, a number's digits) while holding the same document.
- A `tinyint(1)` is copied as a number, not a boolean, and an unsigned `bigint` as `numeric(20,0)`.
- A `TIME` outside one day and a zero date (`0000-00-00`) are passed on as the server's text. A PostgreSQL destination can't hold either and stops the run as a configuration error naming the column.
- With **Rows per run**, an `ENUM` or `SET` column in the cursor or key is ordered as text, which no index helps.
- `verify-ca` and `verify-identity` check the server's certificate against the authorities the host trusts. A connection can't carry a CA certificate of its own, so a private CA goes into the images' trust store.
- There is no cloud credential sign-in (IAM or Microsoft Entra).

### Azure Cosmos DB

- Columns and types come from a container's 1,000 newest documents. An older document with a property they lack, or a value that doesn't fit, fails the run as a configuration error that names it. Read such a container with **Columns: The whole document**.
- Deletes reach the destination only under `FULL_LOAD`, which reads the whole container and pays the request units for it. `CDC` reads the change feed's latest version mode, which never reports a delete, so it takes only `IGNORE`.
- An `INCREMENTAL` run takes only documents changed a minute or more before it began, so the newest minute's changes arrive a run later. If one partition stamps `_ts` more than a minute behind another, a change could still be missed. `CDC` reads from a saved place and has neither limit.
- An `INCREMENTAL` run reads the last run's `_ts` second again. Those documents are read twice and written once.

## Destinations

### Every destination

- **Data loss found by a run.** The wizard and the edit form ask you to accept a column the destination holds less of. Creating or editing a pipeline through the API or the `ferryman` command saves what the request names without reading the source. A loss nobody accepted is then found by the next run, which stops before it writes and waits for someone to accept it on the pipeline's page.
- A `numeric` without precision becomes `decimal(38,18)` on SQL Server, Delta and Snowflake. Values are rounded to 18 decimal places, and one with more than 20 digits before the point fails the run as a configuration error.
- PostgreSQL text can't hold the character U+0000, so Ferryman drops it there (`a\0b` arrives as `ab`). The other destinations keep it.
- SQL Server's `float` can't hold NaN or infinity. A row with one stops the run as a configuration error that names the column.
- **Two connections to one database** are recognized as one only by their settings: the same host (or server, storage account, or S3 region), port and database. An IP address and a host name, two names for one server, or a different user are not matched. Ferryman then doesn't refuse two pipelines writing one table, or a pipeline writing the table it reads. Give each database one connection.

### SQL Server

- A text key value may be 450 characters, a binary one 900 bytes, and the key as a whole 900 bytes. A row past that fails the run as a configuration error: a value cut short could land on another row's key.
- Keys that differ only in trailing spaces (`a` and `a `) are one key, as SQL Server compares them. A row with one overwrites the row with the other.
- JSON and arrays are stored as JSON text.
- In a table that existed first, a `varchar` or `char` column is changed to `nvarchar`, because `varchar` can't hold every character a source can send. A key column can't be altered and stays as it is: a run that reads a character it can't store stops as a configuration error that names it. To take such values, drop the key or index on the column, alter it to `nvarchar`, and add the key again.

### Delta tables on Blob Storage

- Ferryman doesn't partition or cluster the table. A merge reads the table's files to find the rows it changes, so a large table makes every run slower.
- Every run adds files, and `REPLACE`, widening and rebuilding leave the replaced ones behind. Run `OPTIMIZE` and `VACUUM` yourself.
- A run signed in with a cloud credential uses one token. A run longer than the token's lifetime (about an hour) fails at its commit and is retried.
- Each run stages its rows on the worker's local disk, compressed, so the worker needs room for one run's rows.
- Only key columns are NOT NULL, whatever the source declares.
- A column name with spaces or characters such as `,;{}()=` is written as it is. Some readers, Spark among them, may refuse it without column mapping.

### Snowflake

- Ferryman signs in with a key pair only: no password, OAuth or cloud credential.
- Snowflake doesn't enforce the primary key Ferryman declares. Another writer can add a second row for a key, and Ferryman's merge then updates both.
- Every run resumes the warehouse, which runs until its auto-suspend. A pipeline that runs every few minutes keeps it running.
- Under upper snake case, Ferryman can't write a source column whose name has a character outside ASCII, or two columns whose names become one. Leave them out, or create the pipeline with **As in the source**. The choice is fixed once the pipeline is created.
- A value larger than Snowflake holds (16 MiB of text, JSON or an array; 8 MiB of binary) stops the run as a configuration error that names the column. So does a `time` of `24:00:00`, which PostgreSQL allows.
- An array is written as a JSON array of its elements, without a PostgreSQL array's own lower bound. A JSON number with more than 64 digits either side of the point is stored as a double, or refused.
- A run's rows wait on the worker's disk, up to 64 MiB at a time before each upload.

### When the source's columns change

- A renamed source column is one column dropped and one added. The old one stays, empty in new rows, and the new one starts empty in the rows already there.
- A rebuilt column is filled only in the rows the source still has. Rows the source deleted keep their earlier values only in `<column>_before_<yyyymmdd>`. An index on the kept column stays with it, so the new column has none until you add one.
- A key column is never rebuilt, and neither is a PostgreSQL column that a view reads. The run stops, as under `STOP`.
- A lineage column turned on after a pipeline has run is empty in the rows already there. One turned off is kept and no longer written.

## Connections

### Runs at once

- The limit is per connection, not per server. Several connections to one server each need their own, and their limits don't add up.
- It bounds load. A hard cap on sessions belongs on the database server.
- A canceled run, or one past its time limit, keeps its place until its worker releases the database connection, for at most `FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS` (10 minutes by default). A database call that outlasts the threshold overlaps the run that takes its place. With the defaults, that is a PostgreSQL CDC read, which ends by its own deadline of 15 minutes: raise the threshold to cover it.
- A cancel or a time limit doesn't interrupt a bulk copy into SQL Server that is under way: the run stops when that copy is done, or after five minutes if it never answers. A batch goes as several copies, a few megabytes each at first and larger while they are quick, and a copy whose connection drops is sent again, up to three times, before the run fails and is retried.
- Newer runs that need only one of two limited connections can pass a run that needs both ([operating notes](./operations.md)).
- A pipeline's page, the Catalog and Data flow show a held-back run as queued. The run, in a runs list, says what it is waiting on.
- A job's SQL step doesn't count toward the limit.

### The check before a connection is saved

- The app makes the check. The API saves a connection unchecked, so a script can set connections up ahead of their databases.
- It asks PostgreSQL and SQL Server what the user may do in the connection's schema, as a whole and not for one table. A connection with no schema set is checked only for connecting.
- It can ask MySQL only whether the database is there. It doesn't ask Snowflake what a role may create, or a Delta destination whether it may write: both show as not checked.
- It checks a Blob Storage or Cosmos DB source by reading it.

### Environment variables that stop Delta tables

delta-rs, which reads and writes Delta tables, takes credentials from the environment over a connection's own. A worker or API refuses, with a message that names the variable:

- Delta reads and writes signed with a SAS, while `AZURE_STORAGE_ACCOUNT_KEY` (or `_ACCESS_KEY`, `_MASTER_KEY`) is set;
- a Delta read on S3 through a connection's own access key, while `AWS_SESSION_TOKEN` is set.

## Jobs

- Steps run in order, and only neighboring steps can run side by side. No step waits for two separate branches, and none runs only when another fails.
- A pipeline is a step of one job at most, and only while its schedule is Manual.
- A failed job run doesn't resume by itself: the next scheduled run starts from the first step. A person can retry the job's latest run from the step it stopped at, while the job has the same steps in the same order. A retry runs the steps as they are now, never the failed run's copy.
- When one of the steps running side by side fails, the others are not stopped, and the job doesn't limit how many run at once.
- A job run that reaches a paused pipeline, or a paused or disabled connection, waits until that is put right, the run is canceled, or a step beside it fails. It sends one alert after an hour, and a scheduled job starts no new run meanwhile. A disabled pipeline fails the job run once the steps beside it have finished.
- A job moves to its next step on the scheduler's tick, a few seconds after the last one ends.
- Deleting a job keeps its pipelines and their runs. A failed run that was one of its steps and has retries left is then retried by the pipeline's own rule.
- Jobs are not part of the [`ferryman` command's files](./files.md).

### SQL steps

- PostgreSQL, SQL Server and Snowflake only. A Delta destination has no engine to run SQL.
- A [parameter](./using.md#parameters) is a value: it can't stand for a table, a column or a piece of SQL, and there is no other templating (no loops, no conditions).
- A parameter's value holds at most 256 bytes, on every destination: it is Snowflake's limit for a session variable.
- A SQL step's result can't be a parameter: a later step can name the rows it affected and its times, not a row it selected.
- A parameter can't be a secret: its value shows on the job run's page.
- On SQL Server a parameter inside a quoted string is a syntax error, and on PostgreSQL and Snowflake the string holds the expression Ferryman put there, not the value. Write it bare.
- A step returns no result set. It reports the rows its last statement changed, when the database says.
- On PostgreSQL, a statement that can't run inside a transaction (`VACUUM`, `CREATE INDEX CONCURRENTLY`, `CREATE DATABASE`) fails.
- On SQL Server, the text is one batch: `GO` is a client tool's word and fails.
- On Snowflake, DDL commits by itself, so a failure after a `CREATE` or `ALTER` leaves that change in place.
- If a worker dies while a step runs, whether its SQL finished is unknown. The step fails once the scheduler notices, and runs again only if it has retries.
- A step's error is on the job run's page only. The alert says which step failed, because a database's message can quote a row's values.
- Data flow draws no SQL step, since Ferryman doesn't know which tables it touches. The Runs page lists pipeline runs only: a SQL step's attempts are on its job run's page.

## Alerts

- Delivery is at least once. A scheduler that dies after a receiver accepted an alert, but before recording it, sends it again.
- No alerts are sent while the scheduler is down. Watch its last tick in Prometheus.
- A pipeline that fails and also misses its SLA sends an alert for each.
- A failed run with a retry left never alerts if the retry doesn't happen: after a pause, a disable, a cancel, or an edit, restart, connection change or **Run now** that replaced it.
- An organization with no alert channel sees an expiring API key only on the API keys page.

## Access and sign-in

### Organizations, teams and connections

- **One organization per deployment.** Groups that must not see each other's pipelines and runs at all, such as separate companies, each run a deployment of their own.
- **A team decides who can use a connection, not who can see it.** Everyone sees every connection, pipeline and run. Restricting a connection to a team limits using its credentials and changing or running its pipelines, which needs both of a pipeline's connections. Admins can always use it.
- An unrestricted connection is open to everyone with `connections:use`, users and keys alike.
- Teams are made in the app, never from the identity provider's groups or from files. An alert channel belongs to the organization, and an API key is in no team.

### Secret stores

- Azure Key Vault only, in the public Azure cloud. Only a connection's secrets are read from one.
- Every connection Ferryman opens reads its secrets again: nothing is cached, and a vault that is down stops the runs that need it.
- A connection reads a secret's current version, never a pinned one.
- With the host's identity, the API and the workers both need it.

### API keys

- A key that operates pipelines on a restricted connection must list that connection. The list is fixed when the key is made, like its permissions.
- Rotation has no overlap: the old secret stops working the moment the new one is issued.
- The request limit is one number for every key.

### Single sign-on

- OpenID Connect only, with one provider per deployment. No SAML.
- Ferryman never creates users or sets roles from the provider. You add a user in Ferryman first, and the provider's user is matched by email. Adding a user asks for a password even when they will never use it.
- Someone removed at the provider stays signed in while they keep using Ferryman: a session ends 12 hours after its last request (`FERRYMAN_API_SESSION_MAX_AGE_SECONDS`), not after sign-in. To end one, delete the user in Ferryman or reset their password. Changing their role doesn't, and signing out of Ferryman doesn't sign out of the provider.
- The provider's settings are read when the API starts. Its discovery document and signing keys are kept for an hour, and a key it rotates in is picked up at the next sign-in that uses it.

### More than one API process, and proxies

- Sign-in failures and key requests are counted per API process, and a restart clears the counts.
- Behind a proxy, the client's address is the proxy's unless the proxy is in `FERRYMAN_TRUSTED_PROXIES`. A key's allowed addresses depend on that list being right: a listed range that clients can reach lets them claim any address.

### Host names resolved again

Ferryman checks where a connection's host name points before it connects, and pins the connection to that address. Four clients make their own connections and resolve the name again:

- SQL Server's driver, because Azure SQL's gateway refuses a login made to an IP address. A name rebound to Ferryman's database or the cloud metadata service gets nowhere: neither speaks SQL Server's protocol.
- delta-rs, always to `<account>.blob.core.windows.net` or `s3.<region>.amazonaws.com`, in Microsoft's and Amazon's zones.
- Snowflake's driver, to `<account>.snowflakecomputing.com` and the stage storage Snowflake names.
- An egress proxy (`HTTPS_PROXY`) sending an alert.

## Not tested against the real service

These work against the stand-ins named, and haven't been run against the service itself.

- **Amazon S3 and Blob Storage requests:** tested against MinIO and Azurite. Regions, storage classes and the Blob Storage change feed follow the services' references.
- **Blob Storage with a hierarchical namespace (ADLS Gen2):** neither the folder picker nor the Delta destination.
- **Single sign-on:** tested against Keycloak. Microsoft Entra ID, Okta and Google weren't tried.
- **Cosmos DB:** `FULL_LOAD` and `CDC` have run against a real account. A range splitting or merging was never tested: Ferryman relies on the Cosmos DB client library to follow it.
- **MySQL and MariaDB:** MySQL 8.4 and MariaDB 11.4 only. A zero `timestamp` under `CDC`, and a `TIME` outside one day on destinations other than PostgreSQL, weren't tried.
- **Snowflake:** not on an account behind PrivateLink.
- **Secret stores:** reading a secret from Azure Key Vault and signing in with a host's identity (AKS workload identity, App Service or Container Apps, a virtual machine) are tested against stand-ins built from Microsoft's references.
- **Not measured:** how much faster a Blob Storage listing in parts or several Cosmos DB ranges at once are against a real account, and how far apart Cosmos DB partitions' clocks can be.
