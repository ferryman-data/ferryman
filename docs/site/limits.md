# Known limits

This page lists what Ferryman doesn't do, and where it behaves in a way you might not expect. Each section starts with the limits that most people meet.

## Reading

### Incremental reads

- An `INCREMENTAL` run reads only committed rows past its watermark. If a row is committed after a run but has a cursor value below that run's watermark, no run ever reads it. This happens with a long transaction, or when `updated_at` is set at the start of the transaction.
- Under `APPEND`, a later row whose cursor value exactly equals the watermark is missed too.
- When that matters, use a cursor that is set at commit, or use `FULL_LOAD` or `CDC`. To read rows that were missed, use **Restart from…** with a run from before the gap.

### Rows per run

- Each part reads in cursor order and then key order, starting where the last part stopped. Give the table an index on the cursor column and then the key. Without one, each part scans and sorts the rest of the table, so a 100-million-row backfill in parts of one million reads the table about 50 times in all.
- For a SQL Server source, the worker logs a warning when it finds no such index.
- Rows with a NULL cursor come last on PostgreSQL, and first on SQL Server and MySQL. Every run reads them, so a table with many NULL cursors backfills those rows on every run.
- A folder of files stops at the end of the file that reaches the cap, so a run can read past the cap by up to one file. **Files per run** caps a run by files instead, or as well.
- **Rows per run** can't read these in parts: a Delta table, a Cosmos DB container, a view, or a table read with an [unverified key](./connectors.md#keys-and-views).
- A Cosmos DB container's `CDC` read has a cap of its own, **Documents per run** ([Reading Azure Cosmos DB](./connectors.md#reading-azure-cosmos-db)). Its `INCREMENTAL` read has no cap.
- If the number of rows left to read is an exact multiple of the cap, the last run of the backfill reads nothing.
- A run that fills a rebuilt column ([when the source's columns change](./connectors.md#when-source-columns-change)) reads the whole table, uncapped.

### Keys and views

- The check for two rows with one key ([keys and views](./connectors.md#keys-and-views)) covers only the rows that one run reads. An incremental run doesn't compare its rows with the rows that earlier runs copied.
- Only PostgreSQL, SQL Server and MySQL declare keys that Ferryman can check your key against. On files, Cosmos DB and Delta tables, Ferryman takes the key as you pick it.
- A unique key that includes a column allowing `NULL` isn't offered, because the database lets two rows with `NULL` in that column exist side by side. If you add such a column to a declared key, the key is unverified too.
- PostgreSQL's materialized views aren't listed.
- A SQL Server indexed view is read like any view, and its unique index isn't offered as a key.
- The many-tables wizard uses each table's primary key, never another unique key. It leaves out views and tables with no primary key.

### Restart from…

- A restart never empties the destination. Rows that the source deleted stay, except after a `CDC` or `CHANGE_TRACKING` re-snapshot with `HARD_DELETE`.
- A restart can't rewind a `CDC` or `CHANGE_TRACKING` pipeline to an earlier position. It can only re-snapshot the pipeline.
- **Restart from…** offers the watermarks of the 20 latest successful runs that history retention kept and that used the current cursor column. It offers none from before the connection last moved. You can't type a value.

## Sources

### Folders of files (Blob Storage and Amazon S3)

- **A file that doesn't fit the folder's columns.** Columns and types come from the folder's 20 newest files ([Reading Blob Storage](./connectors.md#reading-blob-storage)). An older file can have a column that those files lack, or a value that its column's type can't hold. What happens then depends on how the pipeline reads:
  - `INCREMENTAL` with **Merge** ends the run before that file, widens the pipeline's columns, and reads on in the next run. A folder whose files changed shape many times takes that many more runs.
  - `FULL_LOAD` fails as a configuration error that names the file and the row. So does the full read that fills a rebuilt column. Read the folder with `INCREMENTAL`, or rewrite or move the file.
  - `INCREMENTAL` with **Append** fails the same way, unless the row that doesn't fit is the file's first row. Append never replaces a row, so a file can't be read again from its start. Use **Merge** for such a folder.
- With **Append**, if two files hold the same key, the destination keeps the row that was written first. When both files are read in one run, that is the newer file's row. When they are read in two runs, it is the older file's row. Use **Merge** when a later file can hold a key again.
- Deleting rows from a file, or deleting a file, doesn't delete rows from the destination. The exception is `FULL_LOAD` with `HARD_DELETE`, `SOFT_DELETE` or `REPLACE`.
- A column that the pipeline once had stays after every file that had it is gone, until you restart the pipeline from the beginning.
- Gzip is the only compression that Ferryman reads. It reads gzip only for CSV and JSON Lines, and only when the file's name ends in `.gz`.
  - A `.json.gz`, a `.zip` or a file in any other compression (`.bz2`, `.zst`) is skipped without an error, like any file that isn't data.
  - A gzip file named `.csv`, or a file stored plain with a `Content-Encoding` of gzip, fails as unreadable CSV.
  - Parquet's own compression is read.
- One value in a CSV file may be up to about 67 million characters.
- The worker holds a Parquet file's largest row group in memory, and up to 64 MiB of files fetched ahead.
- The wizard's folder picker lists one level at a time, up to 5,000 folders and files. Past that number it says so, and you can type the start of a name. The picker offers every folder, whether or not a pipeline can read what the folder holds.
- Setting up a pipeline samples the folder's first 5,000 names. A column that only newer files have therefore shows up at the first run, not in the wizard. If you pick a key from the sample and those newer files lack it, the first run fails.

### Blob Storage

- A run lists the whole folder once, however few of its files are new. A folder of hundreds of thousands of files spends minutes on that listing. The run lists several parts of the folder at once. This helps most when names are spread out (dated folders, random ids) and least when all names share a long start.
- **Find new files by: The account's change feed** avoids the listing, at a cost. A file is found an hour or two after it lands, and a run reads the records of every container's changes in the account for its window. If a pipeline's feed can't reach the pipeline's last place, the pipeline lists the folder again.
- A Delta table whose folder has a percent code in its name, such as `a%20b`, can't be read. Ferryman refuses the pipeline with a message that says so. A folder of files with such a name is read like any other.
- A cloud credential's token is renewed during the read of a folder, but not during the read of a Delta table. A Delta read that lasts longer than the token's life (about an hour) fails and is retried.

### Amazon S3

- The connector reads from `s3.<region>.amazonaws.com` only. It reads no S3-compatible service at another address, and no China or GovCloud region.
- S3 has no change feed, and a run lists a folder 1,000 files per request.
- A Delta table whose folder has a space or a `%` in its name can't be read. Ferryman refuses the pipeline with a message that says so. A folder of files with such a name is read like any other.

### MySQL and MariaDB

- `CDC` needs `binlog_row_metadata = FULL`. Neither server sets it by default, and MySQL before 8.0.14 and MariaDB before 10.5 don't have it. Read those versions with `FULL_LOAD` or `INCREMENTAL`.
- `CDC` follows the binary log by file and position, not by GTID, and nothing holds the log for a pipeline. The next run reads the whole table again after a failover, or when the server purges a file that a pipeline hasn't read (a pause longer than the log's retention).
- Each `CDC` pipeline reads the whole log from its own place and keeps only its own table's changes. Ten pipelines on one server read the log ten times.
- `CDC` stops as a configuration error on any of these:
  - a compressed binary log (`binlog_transaction_compression`, `log_bin_compress`);
  - a change whose row holds a zero date;
  - an XA transaction;
  - a statement-logged change.

  After an XA transaction or a statement-logged change, you have to restart the pipeline from the beginning. Ferryman matches a statement by the table's name appearing in it, so a statement on a same-named table of another database stops the run too.
- `CDC` can't read a table that a foreign key changes with `CASCADE` or `SET NULL`, except on MySQL 9.6 or later ([MySQL CDC prerequisites](./connectors.md#mysql-cdc-prerequisites)).
- A `CDC` snapshot isn't one consistent read. Rows that change while the snapshot runs are corrected by the changes read after it, in the same run.
- A JSON document read by `CDC` is written again from the log's binary form. Its text can differ from a query's text (key order, spacing, a number's digits) while it holds the same document.
- A `tinyint(1)` is copied as a number, not a boolean. An unsigned `bigint` is copied as `numeric(20,0)`.
- A `TIME` outside one day and a zero date (`0000-00-00`) are passed on as the server's text. A PostgreSQL destination can't hold either, and stops the run as a configuration error that names the column.
- With **Rows per run**, an `ENUM` or `SET` column in the cursor or key is ordered as text, and no index helps with that order.
- `verify-ca` and `verify-identity` check the server's certificate against the authorities that the host trusts. A connection can't carry a CA certificate of its own, so a private CA goes into the images' trust store.
- There is no cloud credential sign-in (IAM or Microsoft Entra).

### Azure Cosmos DB

- Columns and types come from a container's 1,000 newest documents. If an older document has a property that those documents lack, or a value that doesn't fit, the run fails as a configuration error that names it. Read such a container with **Columns: The whole document**.
- Deletes reach the destination only under `FULL_LOAD`, which reads the whole container and pays the request units for it. `CDC` reads the change feed's latest version mode, which never reports a delete, so `CDC` takes only `IGNORE`.
- An `INCREMENTAL` run takes only documents that changed a minute or more before the run began, so the newest minute's changes arrive one run later. If one partition stamps `_ts` more than a minute behind another, a change could still be missed. `CDC` reads from a saved place and has neither limit.
- An `INCREMENTAL` run reads the last run's `_ts` second again. Those documents are read twice and written once.

## Destinations

### Every destination

- **Data loss found by a run.** A pipeline can be saved with a column that the destination holds less of and nobody accepted. The next run finds the loss. It stops before it writes, and waits for someone to accept the loss on the pipeline's page. Whether saving asks first depends on how the pipeline is saved:
  - **The wizard and the edit form** ask you to accept the loss.
  - **The `ferryman` command** asks for a new pipeline: its plan has an error until the pipeline's document accepts the loss ([Data loss in a plan](./files.md#data-loss-in-a-plan)). For an edit, the plan reports the loss and the edit is still saved.
  - **The API** doesn't ask. Creating or editing a pipeline through it saves what the request names without reading the source.
- A `numeric` without precision becomes `decimal(38,18)` on SQL Server, Delta and Snowflake. Values are rounded to 18 decimal places. A value with more than 20 digits before the point fails the run as a configuration error.
- PostgreSQL text can't hold the character U+0000, so Ferryman drops it there (`a\0b` arrives as `ab`). The other destinations keep it.
- SQL Server's `float` can't hold NaN or infinity. A row with either one stops the run as a configuration error that names the column.
- **Two connections to one database** are recognized as one only by their settings: the same host (or server, storage account, or S3 region), port and database. Ferryman doesn't match an IP address with a host name, two names for one server, or connections with different users. In those cases Ferryman doesn't refuse two pipelines that write one table, or a pipeline that writes the table it reads. Give each database one connection.

### SQL Server

- A text key value may be up to 450 characters, a binary key value up to 900 bytes, and the key as a whole up to 900 bytes. A row past those limits fails the run as a configuration error, because a value cut short could land on another row's key.
- Keys that differ only in trailing spaces (`a` and `a `) are one key, because SQL Server compares them as equal. A row with one overwrites the row with the other.
- Two source columns whose names differ only in case (`Name` and `name`) can't both be copied to a database whose collation ignores case. The run stops as a configuration error that names them.
- JSON and arrays are stored as JSON text.
- In a table that existed before the pipeline, Ferryman changes a `varchar` or `char` column to `nvarchar`, because `varchar` can't hold every character that a source can send.
  - A key column can't be altered and stays as it is. A run that reads a character the column can't store stops as a configuration error that names the column.
  - To take such values, drop the key or index on the column, alter the column to `nvarchar`, and add the key again.

### Delta tables on Blob Storage

- Ferryman doesn't partition or cluster the table. A merge reads the table's files to find the rows it changes, so a large table makes every run slower.
- Every run adds files, and `REPLACE`, widening and rebuilding leave the replaced files behind. Run `OPTIMIZE` and `VACUUM` yourself.
- A run that signs in with a cloud credential uses one token. A run longer than the token's lifetime (about an hour) fails at its commit and is retried.
- Each run stages its rows on the worker's local disk, compressed, so the worker needs room for one run's rows.
- Only key columns are NOT NULL, whatever the source declares.
- A column name with spaces or characters such as `,;{}()=` is written as it is. Some readers, Spark among them, may refuse such a name without column mapping.

### Snowflake

- Ferryman signs in with a key pair only. It doesn't sign in with a password, OAuth or a cloud credential.
- Snowflake doesn't enforce the primary key that Ferryman declares. Another writer can add a second row for a key, and Ferryman's merge then updates both rows.
- Every run resumes the warehouse, which then runs until its auto-suspend. A pipeline that runs every few minutes keeps the warehouse running.
- Under upper snake case, Ferryman can't write a source column whose name has a character outside ASCII, or two columns whose names become one name. Leave those columns out, or create the pipeline with **As in the source**. The choice is fixed once the pipeline is created.
- A value larger than Snowflake holds stops the run as a configuration error that names the column. The limits are 16 MiB of text, JSON or an array, and 8 MiB of binary. A `time` of `24:00:00`, which PostgreSQL allows, stops the run in the same way.
- An array is written as a JSON array of its elements, without a PostgreSQL array's own lower bound.
- A JSON number with more than 64 digits on either side of the point is stored as a double, or refused.
- A run's rows wait on the worker's disk, up to 64 MiB at a time, before each upload.

### When the source's columns change

- A renamed source column counts as one column dropped and one column added. The old column stays and is empty in new rows. The new column starts empty in the rows that are already there.
- A rebuilt column is filled only in the rows that the source still has. Rows that the source deleted keep their earlier values only in `<column>_before_<yyyymmdd>`. An index on the kept column stays with it, so the new column has no index until you add one.
- A key column is never rebuilt, and neither is a PostgreSQL column that a view reads. The run stops, as it does under `STOP`.
- A lineage column that you turn on after a pipeline has run is empty in the rows that are already there. A lineage column that you turn off is kept and no longer written.

## Connections

### Runs at once

- The limit is per connection, not per server. Several connections to one server each need their own limit, and their limits don't add up.
- The limit bounds load. A hard cap on sessions belongs on the database server.
- A canceled run, or a run past its time limit, keeps its place until its worker releases the database connection, for at most `FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS` (10 minutes by default). A database call that outlasts the threshold overlaps the run that takes its place. With the defaults, that call is a PostgreSQL CDC read, which ends by its own deadline of 15 minutes. Raise the threshold to cover it.
- A cancel or a time limit doesn't interrupt a bulk copy into SQL Server that is under way. The run stops when that copy is done, or after five minutes if the copy never answers.
- A batch goes to SQL Server as several copies, a few megabytes each at first and larger while they are quick. A copy whose connection drops is sent again, up to three times, before the run fails and is retried.
- Newer runs that need only one of two limited connections can pass a run that needs both ([operating notes](./operations.md)).
- A pipeline's page, the Catalog and Data flow show a held-back run as queued. In a runs list, the run says what it is waiting on.
- A job's SQL step doesn't count toward the limit.

### The check before a connection is saved

- Only the app makes the check. The API saves a connection unchecked, so a script can set up connections ahead of their databases.
- The check asks PostgreSQL and SQL Server what the user may do in the connection's schema as a whole, not in one table. A connection with no schema set is checked only for connecting.
- The check can ask MySQL only whether the database is there.
- The check doesn't ask Snowflake what a role may create, or a Delta destination whether it may write. Both show as not checked.
- The check tests a Blob Storage or Cosmos DB source by reading it.

### Environment variables that stop Delta tables

delta-rs, which reads and writes Delta tables, prefers credentials from the environment to a connection's own. A worker or API therefore refuses the following, with a message that names the variable:

- Delta reads and writes signed with a SAS, while `AZURE_STORAGE_ACCOUNT_KEY` (or `_ACCESS_KEY`, `_MASTER_KEY`) is set;
- a Delta read on S3 through a connection's own access key, while `AWS_SESSION_TOKEN`, `AWS_TOKEN`, `SESSION_TOKEN` or `TOKEN` is set, in upper or lower case.

## Jobs

- Steps run in order, and only neighboring steps can run side by side. No step waits for two separate branches, and no step runs only when another fails.
- A pipeline can be a step of one job at most, and only while its schedule is Manual.
- A failed job run doesn't resume by itself. The next scheduled run starts from the first step.
- A person can retry the job's latest run from the step where it stopped, as long as the job still has the same steps in the same order. A retry runs the steps as they are now, never the failed run's copy of them.
- When one of several steps running side by side fails, the other steps are not stopped. The job doesn't limit how many steps run at once.
- A job run that reaches a paused pipeline, or a paused or disabled connection, waits. It waits until the pipeline or connection is back, the run is canceled, or a step beside it fails. It sends one alert after an hour, and a scheduled job starts no new run in the meantime.
- A disabled pipeline fails the job run once the steps beside it have finished.
- A job moves to its next step on the scheduler's tick, a few seconds after the last step ends.
- Deleting a job keeps its pipelines and their runs. If a failed run was one of the job's steps and has retries left, the pipeline's own retry rule then retries it.
- Jobs are not part of the [`ferryman` command's files](./files.md).

### SQL steps

- SQL steps run on PostgreSQL, SQL Server and Snowflake only. A Delta destination has no engine to run SQL.
- A [parameter](./using.md#parameters) is a value. It can't stand for a table, a column or a piece of SQL, and there is no other templating (no loops, no conditions).
- A parameter's value holds at most 256 bytes on every destination, because that is Snowflake's limit for a session variable.
- A SQL step's result can't be a parameter. A later step can name the rows that the step affected and its times, but not a row that it selected.
- A parameter can't be a secret, because its value shows on the job run's page.
- Write a parameter bare, not inside a quoted string. On SQL Server, a parameter inside a quoted string is a syntax error. On PostgreSQL and Snowflake, the string holds the expression that Ferryman put there, not the value.
- A step returns no result set. It reports the rows that its last statement changed, when the database says.
- On PostgreSQL, a statement that can't run inside a transaction (`VACUUM`, `CREATE INDEX CONCURRENTLY`, `CREATE DATABASE`) fails.
- On SQL Server, the text is one batch. `GO` is a client tool's word, and it fails.
- On Snowflake, DDL commits by itself, so a failure after a `CREATE` or `ALTER` leaves that change in place.
- If a worker dies while a step runs, nobody knows whether the step's SQL finished. The step fails once the scheduler notices, and runs again only if it has retries.
- A step's error is on the job run's page only. The alert says only which step failed, because a database's message can quote a row's values.
- Data flow draws no SQL step, because Ferryman doesn't know which tables the step touches.
- The Runs page lists pipeline runs only. A SQL step's attempts are on its job run's page.

## Alerts

- Delivery is at least once. If the scheduler dies after a receiver accepted an alert but before the scheduler recorded it, the scheduler sends the alert again.
- No alerts are sent while the scheduler is down. Watch its last tick in Prometheus.
- A pipeline that fails and also misses its SLA sends an alert for each.
- A failed run with a retry left never alerts if the retry doesn't happen. That is the case after a pause, a disable or a cancel, and after an edit, restart, connection change or **Run now** that replaced the retry.
- An organization with no alert channel sees an expiring API key only on the API keys page.

## Access and sign-in

### Organizations, teams and connections

- **One organization per deployment.** Groups that must not see each other's pipelines and runs at all, such as separate companies, each run a deployment of their own.
- **A team decides who can use a connection, not who can see it.** Everyone sees every connection, pipeline and run. Restricting a connection to a team limits who can use its credentials and who can change or run its pipelines. Changing or running a pipeline needs both of the pipeline's connections. Admins can always use a restricted connection.
- An unrestricted connection is open to everyone with `connections:use`, users and keys alike.
- Teams are made in the app, never from the identity provider's groups or from files.
- An alert channel belongs to the organization, and an API key is in no team.

### Secret stores

- Azure Key Vault is the only secret store, and only in the public Azure cloud. Only a connection's secrets are read from a store.
- Every connection that Ferryman opens reads its secrets again. Nothing is cached, so a vault that is down stops the runs that need it.
- A connection reads a secret's current version, never a pinned one.
- When a store signs in with the host's identity, the API and the workers both need that identity.

### API keys

- A key that operates pipelines on a restricted connection must list that connection. The list is fixed when the key is made, like the key's permissions.
- Rotation has no overlap. The old secret stops working the moment the new one is issued.
- The request limit is one number for every key.

### Single sign-on

- Ferryman supports OpenID Connect only, with one provider per deployment. It doesn't support SAML.
- Ferryman never creates users or sets roles from the provider. You add a user in Ferryman first, and Ferryman matches the provider's user by email. Adding a user asks for a password even when the user will never use it.
- Someone who is removed at the provider stays signed in for as long as they keep using Ferryman. A session ends 12 hours after its last request (`FERRYMAN_API_SESSION_MAX_AGE_SECONDS`), not 12 hours after sign-in.
- To end a session, delete the user in Ferryman or reset their password. Changing their role doesn't end it, and signing out of Ferryman doesn't sign the user out of the provider.
- The provider's settings are read when the API starts. Ferryman keeps the provider's discovery document and signing keys for an hour. A key that the provider rotates in is picked up at the next sign-in that uses it.

### More than one API process, and proxies

- Sign-in failures and key requests are counted per API process, and a restart clears the counts.
- Behind a proxy, the client's address is the proxy's address unless the proxy is in `FERRYMAN_TRUSTED_PROXIES`. A key's allowed addresses depend on that list being right. If the list includes a range that clients can reach, those clients can claim any address.

### Host names resolved again

Ferryman checks where a connection's host name points before it connects, and pins the connection to that address. Four clients make their own connections and resolve the name again:

- SQL Server's driver, because Azure SQL's gateway refuses a login made to an IP address. A name rebound to Ferryman's database or to the cloud metadata service gets nowhere, because neither speaks SQL Server's protocol.
- delta-rs, which always connects to `<account>.blob.core.windows.net` or `s3.<region>.amazonaws.com`, in Microsoft's and Amazon's zones.
- Snowflake's driver, which connects to `<account>.snowflakecomputing.com` and the stage storage that Snowflake names.
- An egress proxy (`HTTPS_PROXY`) that sends an alert.

## Not tested against the real service

The features below work against the stand-ins named, and haven't been run against the service itself.

- **Amazon S3 and Blob Storage requests:** tested against MinIO and Azurite. Regions, storage classes and the Blob Storage change feed follow the services' references.
- **Blob Storage with a hierarchical namespace (ADLS Gen2):** neither the folder picker nor the Delta destination has been run against it.
- **Single sign-on:** tested against Keycloak. Microsoft Entra ID, Okta and Google weren't tried.
- **Cosmos DB:** `FULL_LOAD` and `CDC` have run against a real account. A range that splits or merges was never tested. Ferryman relies on the Cosmos DB client library to follow it.
- **MySQL and MariaDB:** tested against MySQL 8.4 and MariaDB 11.4 only. Two cases weren't tried: a zero `timestamp` under `CDC`, and a `TIME` outside one day on destinations other than PostgreSQL.
- **Snowflake:** not tested on an account behind PrivateLink.
- **Secret stores:** reading a secret from Azure Key Vault and signing in with a host's identity (AKS workload identity, App Service or Container Apps, a virtual machine) are tested against stand-ins built from Microsoft's references.
- **Not measured:** how much faster a Blob Storage listing in parts, or several Cosmos DB ranges at once, is against a real account, and how far apart the clocks of Cosmos DB partitions can be.
