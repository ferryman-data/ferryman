# Using Ferryman

The sidebar groups its pages under Data, Monitoring, Access and Settings, below Overview, and shows only the pages your role lets you see: a group with none of them isn't shown. The version the deployment runs is at the foot of the sidebar: quote it when you report a problem. On a screen 1280 pixels wide or more, the round button on the sidebar's right edge folds it into a narrow column of icons, and unfolds it again; Ferryman remembers your choice in that browser.

The round arrow at the end of a list's filters reads the list again, as filtered and paged, without reloading the page.

![The sign-in page](./screenshots/sign-in.png)

## Connections

A connection is one database, as a **source** (read from), a **destination** (written to) or **both**, with one set of settings and one password for both roles. Its name is its own: two connections can't share one, since the wizard and the pipeline pages tell them apart by name. **Both** is offered for a connector that can read and write: Azure Cosmos DB is a source only, and Snowflake a destination only. Pick the role and the connector, fill in its settings, and use **Test** to check it can connect; a connection that is both is tested as each. A connection's role can be changed later, except to take away a role that pipelines use. Passwords are stored encrypted and never shown again; once you change any other setting of a saved connection, its password has to be entered again, so nobody can point stored credentials at another server.

Leave a connection's schema empty to choose one per pipeline in the wizard, or set it to fix every pipeline on that connection to it. For a connection that is both, that fixes where pipelines read and where they write, so leave it empty to read from one schema and write to another. Ferryman refuses to read from its own database, and to connect to link-local addresses and the other addresses cloud platforms keep for their own services (cloud metadata). Changing where a connection points (another server, database, schema or container) restarts every pipeline that change moves from the beginning, since what it read so far came from the old place; pipelines that read everything every run (`FULL_LOAD`) just carry on. It needs the right to edit pipelines, waits for their runs in progress (a retry waiting out its backoff is canceled instead), and is refused when a pipeline would then write a table another pipeline writes, or the table it reads. **Save changes** first asks which pipelines the change would restart and, when there are any, names them in a confirmation, with what moves for each; nothing is saved until you confirm. The restart this sets can't be canceled, since what the pipeline read so far came from the old place, and no run from before the move is offered by **Restart from…** afterwards. A `FULL_LOAD` pipeline later switched to `INCREMENTAL`, `CDC` or `CHANGE_TRACKING` starts from the beginning too. A CDC pipeline's replication slot on the old server is dropped; when the old server can't be reached, saving says which slot to drop there by hand.

**Access** limits who can use a connection's credentials. By default everyone who may use connections can; restrict it and only admins and the roles you tick can test it, browse its schemas and tables, edit or delete it, build a pipeline on it, change a pipeline's behavior on it, or drop its destination table when deleting a pipeline. Everyone still sees it in the list, marked **Restricted**, and in the wizard it is shown but can't be picked. Existing pipelines on it can still be viewed, run, paused and restarted by whoever may operate pipelines: running a pipeline does only what was configured.

**Runs at once** limits how many runs use a connection at one time, for a server that shouldn't carry every worker's load at once. It counts the runs a worker has started that read or write through the connection; a pipeline that does both through one connection counts once. Leave it empty for no limit, which is what every connection has until you set one. The limit is the connection's own: two connections to one server each have theirs. A run it holds back stays queued and says what it waits on, and the workers take other pipelines' runs meanwhile. Lowering it stops no run already going: it applies from the next run to start.

**Checked before it is saved.** Creating a connection, or saving an edit of one, first checks it: a dialog shows that it connects, as a source, a destination or each, and what its credentials may do there (read the tables of its schema; create tables in it). A check that fails stops the save, says why, and where a statement would grant what is missing, gives it; the form stays as you typed it. What a database can't be asked without changing it is listed as not checked, and a right that only some pipelines need is a warning; either way the save is then yours to make. When every check passes the connection is saved at once. Once saved, the dialog stays, saying so over its checks, until you close it. A check never creates a table, a schema or a row. An edit that would restart pipelines says which in the same dialog. **Test** on the list runs the same checks on a saved connection, and so answers that a connection which connects but lacks a right every pipeline needs has failed; a right only some pipelines need is a warning there too, and fails nothing. The check is the app's: the API still saves what it is sent ([API keys](#api-keys)), and offers the check as `POST /api/connections/check`.

**Pause and disable.** Whoever may edit a connection can pause it, for a maintenance window, or disable it. Either way nothing runs through it: no scheduled run, no retry, and no run by hand, for any pipeline that reads or writes through it. Runs already going finish; runs already queued stay queued and start when it is back. A paused connection still takes new pipelines, which wait with the rest; a disabled one takes none. Its pipelines keep their own status throughout, so one you had paused or disabled yourself stays that way when the connection is resumed or enabled. Pipelines that came due meanwhile are queued as soon as it is back, and start as its **Runs at once** allows. A held pipeline shows **Paused** or **Disabled** with the connection's name beside it, and a queued run it holds shows the same in place of Queued.

![The Connections page: each connection with its role, connector, server and schema](./screenshots/connections.png)

![Choosing a new connection's role (source, destination or both) and its connector](./screenshots/connection-new.png)

![The PostgreSQL connection form](./screenshots/connection-postgres.png)

## Pipelines

![The Pipelines page: each pipeline's route, schedule and last run, with its actions](./screenshots/pipelines.png)

**New pipeline** opens a four-step wizard, which keeps your choices if you reload or step away:

1. **Route:** the source connection, schema and table, and where it lands: the destination schema (which you can create from here) and table. Source tables that already have a pipeline on that connection, and destination tables another pipeline writes through any connection to that database, are shown but can't be picked. A pipeline can read and write one database, through a connection that is both or two connections to it, but never write the table it reads: there the destination table starts as `<schema>_<table>`. Names are compared as the database compares them: on SQL Server `dbo.Orders` and `dbo.orders` are one table, on PostgreSQL two. A Snowflake destination also asks how names are written, upper snake case (`ORDER_ID`) or as in the source, and the default table name follows ([Writing to Snowflake](./connectors.md#writing-to-snowflake)).
2. **Columns & key:** the table's columns, the primary key and the columns to copy. A source table's own primary key is picked for you and can't be changed. Every column is copied unless you untick it (see [choosing the columns to copy](#choosing-the-columns-to-copy)).
3. **Behavior:** read strategy, write mode, delete handling, what happens if a column's type changes (see [when the source's columns change](./connectors.md#when-source-columns-change)) and, for `INCREMENTAL`, the cursor column and the rows per run (see [backfilling in parts](#backfilling-a-large-table-in-parts)). Only valid combinations are offered. Last come the **lineage columns**, each off unless you turn it on: **Run that wrote each row** adds `_run_id`, and **When each row first arrived** adds `_first_seen_at` (see [what the options mean](./connectors.md#what-the-options-mean)).
4. **Schedule & review:** the schedule, a time limit for each run (24 hours unless you set one), how a failed run is retried (3 times, the first after 1 minute, each wait twice the last, unless you set otherwise; from no retries to 10, the first after up to an hour, with no wait over 24 hours) and a summary. A pre-flight check connects to the source and runs the checks the first run would. When the destination would hold less than the source in a column copied (SQL Server's seventh fractional digit in PostgreSQL, a `numeric` with no declared scale in SQL Server), it lists the column, and the pipeline is created only once you accept the loss; **Create pipeline** waits for the check's answer, or for word that it couldn't run ([when the destination holds less than the source](./connectors.md#when-the-destination-holds-less-than-the-source)).

![Wizard step 1, Route: source connection and table, destination connection and table](./screenshots/wizard-route.png)

![Wizard step 2, Columns & key: the table's columns, with its primary key picked](./screenshots/wizard-key.png)

![Wizard step 3, Behavior: read strategy, write mode and delete handling](./screenshots/wizard-behavior.png)

![Wizard step 4, Schedule & review: the schedule, the summary and a passed pre-flight check](./screenshots/wizard-schedule.png)

### Pipelines for several tables at once

Above the wizard, **Several tables** makes a pipeline for each of the tables you tick, in one pass:

1. **Route:** one source connection and schema, the tables ticked, and one destination connection and schema. A name filter narrows the list and **Select all shown** ticks what it leaves. Tables that already have a pipeline are shown but can't be ticked. Up to 200 tables a pass.
2. **Behavior** and **Schedule:** chosen once, for every table. For `INCREMENTAL` the cursor is one column name for all; the list shows how many of the ticked tables have each column.
3. **Review & create:** every ticked table, the pipeline it gets and where it writes. Each is checked against the source as a single pipeline is.

What is shared is the source, the destination, the behavior and the schedule. Each table keeps its own primary key, its own destination table (named as the wizard of one names it) and its own pipeline, named `<schema.table> → <destination connection>`. Columns, keys and names can't be changed here: edit a pipeline afterwards, or make it on its own.

A table that can't take the shared setup is **left out**, with the reason beside it, and is never given another setup: one with no primary key at the source, one without the cursor column, one whose destination table or pipeline name is already taken, one the pre-flight check refuses. For a schema whose tables need different setups, make two passes: the tables done in the first can't be ticked in the second.

Each pipeline is created on its own, so one that fails stops none of the others, and **Retry failed** tries only those again. With a schedule other than Manual, every pipeline's first run is queued as soon as it is created; they run as workers are free, ahead of runs queued after them. To keep them from all loading one server at once, set **Runs at once** on its connection first: the review then says the most that go at a time.

A source whose streams are folders (Blob Storage), or that has read settings of its own (Cosmos DB), is set up one pipeline at a time.

A pipeline's page shows where it reads and writes, its settings, row totals, when it runs next, the destination columns no longer in the source, the data loss accepted and any a run found that nobody has, charts of its last 30 successful runs and its run history. Its actions:

| Action | What it does |
|---|---|
| Run now | Queues a run at once, whatever the schedule. A retry waiting out its backoff is canceled in its favor. |
| Pause / Resume | Stops or restarts the schedule. Pausing also cancels what the schedule had queued and no worker has started: a retry waiting out its backoff, the next part of a capped read. A paused pipeline can still be run by hand. |
| Disable / Enable | A hard stop: no schedule, no manual runs, and a run already queued is canceled when a worker picks it up. |
| Restart from… | `INCREMENTAL`, `CDC` and `CHANGE_TRACKING` only. The next run reads from the beginning (a `CDC` or `CHANGE_TRACKING` pipeline takes a new snapshot), or, for `INCREMENTAL`, from the watermark a past successful run left, instead of where the last run stopped. The latest 20 watermarks are listed, each once and as stored; optionally it runs at once. Shown on the page until a run succeeds, and can be canceled until then. Rows already in the destination are matched on the primary key, so nothing is duplicated; nothing is emptied first. Not while a run is in progress; a retry waiting out its backoff is canceled instead. |
| Edit | Name, description, behavior (what happens if a column's type changes and the lineage columns included), key, cursor, the columns copied, rows per run, schedule, time limit and retries. A retry already queued keeps the wait it was given, and raising the retries after the latest run failed for good retries it. The source table and the destination can't be changed, behavior can't change while a run is in progress (a retry waiting out its backoff is canceled instead), and the read strategy and cursor column can't change while a restart from a past watermark is pending. Changing the read strategy, key or cursor needs the table's columns: until they have loaded (or if they couldn't be), and for a role without "Browse tables and schemas through a connection's credentials, and create schemas", those three stay as saved, and everything else can still change. `CDC` is offered only for a table that has a change feed, which for Blob Storage means a Delta table. |
| Delete | Removes the pipeline and its history; optionally drops the destination table too. Anything it couldn't clean up after it (its CDC replication slot, its staging table) is named in a message that stays until you close it. |

![A pipeline's page: its route and settings, row totals, next run, charts of recent runs and its run history](./screenshots/pipeline-detail.png)

### Choosing the columns to copy

On the **Columns & key** step, and when editing a pipeline, each column has a **Copy** box:

- The primary key and, for `INCREMENTAL`, the cursor column are always copied: writes are matched on the key, and the cursor is how a run knows where it got to.
- While every box is ticked, the pipeline copies every column, including any the source table adds later.
- Once you untick one, it copies only the ticked columns. A column the source adds later isn't copied until you tick it in the pipeline's edit form, which shows it unticked.
- A PostgreSQL source's table reads select only the copied columns. Other sources, and CDC changes, carry whole rows, and Ferryman drops the rest before staging them.
- A column left out is never created in the destination. If the destination table already has it, it stays, and the rows already there keep their values in it. Rows updated from then on leave it as it is, new rows have none, and a `REPLACE` empties it.
- Ticking a column that was left out copies it from the next run, into the rows each run writes. Under `MERGE`, the edit form offers to restart from the beginning after saving, so the rows already copied get it too; a `FULL_LOAD` pipeline reads every row on each run, so it doesn't need to. `APPEND` never rewrites a row it already has, so those rows stay without it.
- If the source has the column as NOT NULL, the destination column stays nullable while rows without a value remain, and becomes NOT NULL on the first run after they are filled.
- JSON read whole, as one `payload` column, has no **Copy** boxes: every column is copied.

### Backfilling a large table in parts

An `INCREMENTAL` pipeline reads everything past its watermark in one run, so its first run reads the whole table. On a large table, a dropped connection late in that run means starting again. **Rows per run** caps it:

- A run stops after that many rows, merges them into the destination table and succeeds as any run does.
- The next run is queued at once, whatever the schedule (a `MANUAL` pipeline's included), and starts where the last one stopped. A failed run is retried from the last part that succeeded, so a lost connection costs one part.
- The pipeline's page says **Backfilling** with the rows read so far, and its next run is **Next part of the backfill**. A run that reads fewer rows than the cap ends the backfill, and the schedule takes over again.
- Every run is capped, not only the first: catching up after a long pause is read in parts too.
- Pause the pipeline to stop between parts. Each part's rows are in the destination as soon as it succeeds, so the table fills while the backfill runs.
- Clearing **Rows per run** or changing the key during a backfill, or **Restart from…** one of its parts, skips no rows: the next run reads again from the cursor value the part stopped at.

A capped read goes in cursor order, then primary key order. Add an index on the cursor column then the key (`(updated_at, id)`), or each part sorts the rest of the table; see [known limits](./limits.md).

## Catalog

**Catalog** shows the tables your pipelines write, and what each holds now, metadata only, never a row:

- **The tree:** each kind of database that has a destination connection (PostgreSQL, SQL Server, Snowflake, Azure Blob Storage), its connections, and the schemas or containers and tables its pipelines write. Which tables are listed comes from Ferryman's own records, not from the destination: a table no pipeline writes (another team's, or one kept when its pipeline was deleted) isn't shown.
- **The details** beside the tree show the level you choose, with the levels above it as links back up (**warehouse / dst / orders**): a connection's server and the tables its pipelines write, each with its pipeline; a schema's tables; a table's figures across the top, then its columns (type, whether nulls are allowed, its primary key), each type by the name its database uses: PostgreSQL's short names (`varchar(20)`, `timestamptz`), SQL Server's as declared (`nvarchar(10)`, `numeric(10,2)`), and a Delta table's own (`long`, `array<integer>`); its estimated rows and size, the pipeline writing it and how its last run went, and at the foot where that pipeline reads. A table is read from the destination only when you open it. One whose pipeline hasn't run yet is **Not made yet**.
- **Row counts and sizes** are the database's own estimates (PostgreSQL's statistics, SQL Server's partition counts), never a count of the table, and a table never analyzed has none. SQL Server shows no size, which needs a permission a destination's login seldom has; a Delta table shows neither.
- **Who sees it:** anyone who may both use connections and view pipelines. A restricted connection is listed, marked **Restricted**, with the tables its pipelines write named; its tables are never read.
- **Refresh and filter:** **Refresh** on a table reads its rows, size and columns again, so a run's changes show without reloading the page; on a destination or schema, it reads which tables its pipelines write. **Table name contains** narrows the tables.

![The Catalog: a destination's schemas and tables, one table's columns and the pipeline writing it](./screenshots/catalog.png)

## Data flow

**Data flow**, under Monitoring, is a lineage diagram of where data moves: from the tables pipelines read, through the pipelines, to the tables they write.

- **The figures over it** count what it shows: the pipelines in the window, the rows they read, how many are failing (and which), and the connections they read from and write to.

- **First, connections:** every connection pipelines read from on the left, joined by a line to every one they write to on the right. Each card says how many pipelines use it, how many of them are failing, and the rows they read. A connection that is both a source and a destination has a card on each side. Choose one to see its tables and the pipelines between them; **All connections** goes back.
- **Then, tables and pipelines:** the tables the connection's pipelines read, the pipelines, and the tables they write. A pipeline's card says its status in words (Succeeded, Failed, Queued, Running, Paused, Disabled, No runs yet) and its rows and runs; its name opens it.
- **Rows** are those read by successful runs in the window (**Window**: 24 hours, 7 days or 30 days). A failed run's rows aren't counted: its retry reads them again. A full load reads its whole table on every run, so its count stays high when nothing changed.
- **Status at a glance:** a pipeline's card says its status in words beside a dot in its color (green succeeded, red failed, amber paused, blue queued or running); a failing pipeline's card is outlined in red and its lines are dashed red. Every line ends in an arrowhead at the card the data goes to.
- **Following a path:** point at or focus a card to light it and everything upstream and downstream of it.
- **View: Table** lists every pipeline shown, with where it reads and writes, its status, its successful runs and rows; **Diagram** goes back. The choice stays in the address, so a link keeps it. On a phone the table shows instead of the diagram. The round arrow reads the flow again.
- **Run history:** when [run retention](./operations.md) has removed runs inside the window, or the deployment is younger than it, the foot of the card says when the history kept starts. Retention keeps each pipeline's latest run whatever its age, and those are counted; rows other runs moved before that date may be missing.
- **Who sees it:** anyone who may view pipelines.

![Data flow: a connection's tables, the pipelines between them, their status and the rows they moved](./screenshots/data-flow.png)

## Runs

**Runs** lists every run, newest first, filterable by pipeline and status. The filters and the page are in the address, so a filtered view can be bookmarked or sent to someone, and Back returns to it. A run in progress shows its stage and a live count of rows read. A failed run leads with its error and says whether another attempt is coming; the full traceback is one click away. A queued run held back by a connection's **Runs at once** says so, naming the connection for someone who may see pipelines. A run's details list what it changed in the destination table: columns added, widened, converted or kept, and columns no longer in the source. A run can be canceled while it is queued or running. The database call it is in is interrupted within a heartbeat (`FERRYMAN_WORKER_HEARTBEAT_SECONDS`), which on PostgreSQL and SQL Server rolls back a merge under way; a Delta table's commit already under way still completes. A `CONFIG_ERROR` means the pipeline or a connection needs fixing; it is never retried.

![The Runs page, with a failed run opened to show its error](./screenshots/runs.png)

## Alerts

Under **Alerts** an admin adds webhook channels. Every enabled channel hears:

- a pipeline whose run **failed for good**: a configuration error, a failure with no retry left, or any failure on a paused or disabled pipeline;
- that pipeline **recovering**, at its next successful run;
- an `SLA_DRIVEN` pipeline whose data is older than its SLA (plus a grace of 5%, at least a minute), and its being fresh again. The age counts from its last successful run, or from when it was last resumed, enabled or switched to `SLA_DRIVEN` if that is later: a pipeline back from a long pause has its SLA's time to run before it is late;
- an **API key** two weeks from expiring.

A pipeline that keeps failing alerts once, until it recovers. An alert carries only the last line of the error, never the traceback, which can hold row values, and links to the pipeline when `FERRYMAN_PUBLIC_URL` is set.

Two formats: **Slack** posts `{"text": …}`, which Slack and Mattermost incoming webhooks accept; **JSON** posts the whole event, for a receiver of your own (Microsoft Teams workflows need one). URLs must be `https://`, may not resolve to a link-local address or Ferryman's own database server (checked again before every send, and the send goes to the address checked), and redirects are not followed. A channel's **Send a test alert** button posts one at once; it is disabled while the channel is turned off, and the API refuses one then too.

The scheduler sends alerts in order for each pipeline (a recovery waits behind its failure). It retries a timeout, HTTP 408, 429 or 5xx with backoff for about an hour, and gives up at once on any other answer. A `Retry-After` on a 429 or 503 holds back every alert queued for that channel without spending their attempts. Every attempt is listed on the page.

![The Alerts page: a Slack webhook channel](./screenshots/alerts.png)

## Organization

A deployment is one organization: everyone who signs in works in it, and every connection, pipeline, role, alert channel and API key belongs to it. Its name shows in the sidebar; an admin renames it under **Organization**. There is nothing to create or switch between: separate companies or teams that must not see each other's work run separate deployments.

**Cloud credentials** are the organization's sign-ins to Azure and AWS, set up once under **Organization** for connections to sign in with instead of a database password. A Postgres, Azure SQL, Azure Blob Storage or Azure Cosmos DB connection can sign in with one (**Sign in with: Cloud credential**): Azure Database for PostgreSQL, Azure SQL, Blob Storage and Cosmos DB through Microsoft Entra, and RDS or Aurora PostgreSQL through IAM database authentication. Setting up each cloud, and checking it end to end, is in [Cloud sign-in](./cloud-sign-in.md).

- **Azure:** a Microsoft Entra service principal, as its directory (tenant) ID or domain, the app registration's client ID, and a client secret.
- **AWS:** an IAM access key ID and secret access key, a region, and optionally a role to assume.
- The secret is stored encrypted like a connection's password and never shown again. Changing the client or access key ID needs the secret again.
- **Test sign-in** signs in now and says as whom: the app and directory (from a token for Azure Resource Manager, which any service principal can get), or the AWS ARN (from STS `GetCallerIdentity`, after assuming the role when one is set).
- A new credential is for admins only. An admin can let other roles give connections the credential, or every role that can create connections. Managing credentials needs the `cloud_credentials` permissions (Admin only by default), which an API key can never hold.
- Only the public clouds: Azure Government, Azure China and AWS GovCloud sign-in hosts aren't supported.
- **On a connection:** Ferryman asks the cloud for a token for each connection it opens (a run, a test, a table list) and signs in with it (as the password for Postgres; as an access token, with no user, for Azure SQL; as a bearer token for Blob Storage and Cosmos DB), so nothing on the connection expires. The connection must be encrypted (Postgres SSL mode `require` or stricter; Azure SQL Encrypt `yes` with the certificate checked; Blob Storage and Cosmos DB are always HTTPS), and an Azure token goes only to Azure's own hosts (`.postgres.database.azure.com`, `.database.windows.net`, `<account>.blob.core.windows.net`, `<account>.documents.azure.com`). A connection signs in with a password (or SAS token, or account key) or a credential, never both; switching to a credential deletes its stored password, SAS token or key.
- Giving a connection a credential, or changing the host, port, user or any other setting of a connection that has one, needs the right to use that credential. Renaming the connection doesn't. A credential a connection uses can't be deleted.
- A cloud refusing the sign-in fails the run (Failed, retried), as an unreachable database does, rather than a configuration error: a secret renewed in the cloud fixes it.

![The Organization page: its name and the cloud credentials](./screenshots/organization.png)

![A new Azure cloud credential](./screenshots/cloud-credential-new.png)

## Users, roles and the audit log

Two roles are built in: **Admin** may do everything; **Member** may view, create, edit and operate pipelines, view and use connections, and view runs. Admins can define **custom roles** from individual permissions (each shown in plain words in the role editor) and give them to users. A custom role can be deleted once no user has it and no connection or cloud credential is restricted to it. Nobody can grant a permission they don't hold, or reset the password of, change the role of or delete a user whose role allows more than theirs.

With [single sign-on](./deployment.md#single-sign-on) set up, the sign-in page offers the organization's identity provider, and a user signs in there when their email matches. A user is still added here first, with a role and a password; where passwords are kept for a few accounts only, everyone else's goes unused. The audit log's sign-in events say which way each was made (`method: sso` or `method: password`).

Anyone signed in can change their own password with **Change password**, under their email at the foot of the sidebar: it asks for the current password, and signs them out everywhere, this session included, to sign in again with the new password. Wrong current passwords count toward the sign-in limit below. An admin can't reset their own password from the Users page, which doesn't ask for the current one.

Resetting a user's password signs them out everywhere. Deleting a user, or resetting a password, leaves the API keys they created working; both dialogs name those keys and link to them.

The **audit log** records who did what to which object: sign-ins, and every change to connections, pipelines, runs, users, roles, alert channels, API keys, cloud credentials and the organization's name. Updates record which fields changed, never their values. Reads and failed sign-ins are not recorded. Filter it by area, by who acted and by a range of days; a pipeline, connection or role that still exists is linked to its page. **Download CSV** saves every event the filters match (the newest 10,000 at most; narrow the dates for more).

Sign-in is by email and password. An email's case and surrounding spaces don't matter: `Ann@Example.com` and `ann@example.com` are one user. After 5 failed attempts for one email from one address, further attempts are refused for 15 minutes.

![The Users page](./screenshots/users.png)

![The Roles page: the built-in roles and a custom one](./screenshots/roles.png)

![Editing a custom role: its permissions in plain words](./screenshots/role-edit.png)

![The audit log](./screenshots/audit.png)

## API keys

Scripts and CI call the API with an API key; so does the `ferryman` command, which writes the connections and pipelines out [as files](./files.md). Under **API keys**, choose a name, the permissions the key gets and when it expires (1 to 365 days, 90 by default). The key is shown once; Ferryman stores only its SHA-256.

- **It belongs to the organization**, not to the person who made it, so automation keeps working after they leave. The list shows who created each key and can be filtered by creator.
- **Its permissions are its own**, fixed when it is created: never more than its creator holds, and never any to manage users, roles, other keys, the organization or cloud credentials, so a leaked key can't leave access behind once revoked.
- **Rotate** gives a key a new secret and a new expiry under the same name and permissions. The old secret stops working at once, so update everything that uses it.
- **Revoke** deletes the key; it stops working at once.
- **Expiry:** the page marks a key two weeks before it expires, and the alert channels are told once. A key made to last two weeks or less is meant to be short and never warns.
- **Restricted connections:** a key can use a restricted connection only if it was made listing it, and only connections its maker can use may be listed. A connection the key itself creates restricted, or restricts while it may use it, joins its list: the key gave the credentials or could use them already. Unrestricted connections need no listing. Rotating a key keeps the list, less any connection deleted since and any that whoever rotates it may not use.
- **Allowed addresses:** a key can be limited to addresses and ranges (`203.0.113.0/24`, one per line); from anywhere else it gets `403`. Empty, it works from any address. Unlike its permissions, the list can be changed later, with the key's **Edit addresses** button, by whoever could make the key. The address is the client's as forwarded by the proxies in `FERRYMAN_TRUSTED_PROXIES`.
- **Rate limit:** each key may make `FERRYMAN_API_KEY_RATE_LIMIT` requests a minute (600 by default); past that it gets `429` with `Retry-After`.
- **Audit:** what a key does is in the audit log as "API key &lt;name&gt;".

![The API keys page](./screenshots/api-keys.png)

![A new API key: its expiry, permissions and allowed addresses](./screenshots/api-key-new.png)

Send the key in an `Authorization` header. Through the web app the API is under `/api`:

```bash
curl -H "Authorization: Bearer drk_…" https://ferryman.example.com/api/pipelines
curl -X POST -H "Authorization: Bearer drk_…" https://ferryman.example.com/api/pipelines/<pipeline id>/runs
```

Starting a run answers with the run, `id` included; read it again at `/api/runs/<run id>` until its `status` is `SUCCEEDED`, `FAILED`, `CANCELED` or `CONFIG_ERROR`. The run lists (`/api/runs`, `/api/pipelines/<pipeline id>/runs`) take `queued_after` and `queued_before` (ISO 8601 times, UTC when no offset is given; from the first up to, not including, the second) and `status`, which may be repeated.

Only `Authorization: Bearer drk_…` is read as a key. Such a request is judged by the key alone (a session cookie is ignored) and needs no `X-Requested-With` header, which every other state-changing request must carry. Any other `Authorization` header, such as one a login proxy adds, is ignored and the session decides. Keys start with `drk_`, so a secret scanner can be given that pattern.

The API describes itself at `/openapi.json`, with interactive documentation at `/docs` (through the web app, `/api/openapi.json` and `/api/docs`). Its **Try it out** sends requests with your browser session, so it can read but not change anything: a state-changing request needs the `X-Requested-With` header, which the documentation page doesn't send, and there is no field to enter an API key.
