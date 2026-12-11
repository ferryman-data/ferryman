# Using Ferryman

The sidebar groups its pages under Data, Monitoring, Access and Settings, below Overview, which shows the rows moved, the runs of the last hours, and any job that is failing or has a run waiting on someone. Its **Window** (1 hour, 4 hours or 24 hours; 4 hours unless you choose) sets the hours its Succeeded and Failed counts, its chart of runs and its list of recent runs cover. The chart has one bar for each 5 minutes, 15 minutes or hour of the window, holding the runs queued in it, by how they stand now. It shows only the pages your role lets you see, and hides a group when you can see none of its pages. The foot of the sidebar shows the organization, your email and the version the deployment runs. Quote the version when you report a problem. Click your email to open the account menu, which sets the theme, changes your password and signs you out. The theme is System (follow your device), Light or Dark. Ferryman keeps it with your account, so it is the same in every browser you sign in from. On a screen 1280 pixels wide or more, the round button on the sidebar's right edge folds the sidebar into a narrow column of icons, and unfolds it again. Ferryman remembers the fold in that browser only.

The round arrow at the end of a list's filters reloads the list, with the same filters and page, without reloading the whole page.

![The sign-in page](./screenshots/sign-in.png)

## Connections

A connection is one database. It can be a **source** (Ferryman reads from it), a **destination** (Ferryman writes to it) or **both**, with one set of settings and one password for both roles. Each connection needs a name of its own, because the wizard and the pipeline pages tell connections apart by name. **Both** is offered for a connector that can read and write. MySQL / MariaDB and Azure Cosmos DB are sources only, and Snowflake is a destination only.

Pick the role and the connector, fill in the settings, and use **Test** to check that it can connect. A connection that is both is tested in each role. You can change a connection's role later, but you can't take away a role that pipelines use.

Ferryman stores passwords encrypted and never shows them again. Once you change any other setting of a saved connection, you have to enter its password again. This stops anyone from pointing stored credentials at another server.

Leave a connection's schema empty to choose one per pipeline in the wizard, or set it to fix every pipeline on that connection to that schema. For a connection that is both, the schema fixes where pipelines read and where they write, so leave it empty to read from one schema and write to another.

Ferryman refuses to read from its own database server, by whatever address or pooler a connection reaches it, and from a replica of it. It also refuses to connect to link-local addresses and the other addresses cloud platforms keep for their own services (cloud metadata).

When you change where a connection points (another server, database, schema or container), every pipeline the change moves restarts from the beginning, because what it read so far came from the old place. Pipelines that read everything every run (`FULL_LOAD`) carry on as before. The change needs the right to edit pipelines. You can't save it while a pipeline it moves has a run in progress, whatever that pipeline's read strategy. Wait for the run or cancel it, then save again. A retry waiting out its backoff is canceled instead. Ferryman also refuses the change when a pipeline would then write a table another pipeline writes, or the table it reads.

**Save changes** first asks which pipelines the change would restart. When there are any, it names them in a confirmation, with what moves for each. Ferryman saves nothing until you confirm. You can't cancel the restart this sets, because what the pipeline read so far came from the old place. Afterwards, **Restart from…** offers no run from before the move. A `FULL_LOAD` pipeline that you later switch to `INCREMENTAL`, `CDC` or `CHANGE_TRACKING` starts from the beginning too. Ferryman drops a CDC pipeline's replication slot on the old server. When it can't reach the old server, saving tells you which slot to drop there by hand.

**Access** limits who can use a connection's credentials. By default, everyone who may use connections can. Once you restrict it, only admins and the members of the [teams](#teams) you tick can:

- test it;
- browse its schemas and tables;
- edit or delete it;
- build a pipeline on it;
- change, run, pause, resume, disable, enable, restart or delete a pipeline on it, or cancel one of its runs.

A pipeline has two connections, and acting on it takes the use of both. Everyone still sees the connection in the list, marked **Restricted**, and sees its pipelines and their runs. Someone outside its teams finds those pipelines marked **Restricted** too, with no actions on them. In the wizard the connection is shown but can't be picked. The schedule goes on running a restricted pipeline as before: the restriction is on people and API keys, not on the scheduler.

**Runs at once** limits how many runs use a connection at one time. Use it for a server that shouldn't carry every worker's load at once. It counts the runs a worker has started that read or write through the connection. A pipeline that does both through one connection counts once. Leave it empty for no limit, which is what every connection has until you set one. The limit belongs to the connection, so two connections to one server each have their own. A run that the limit holds back stays queued and says what it is waiting on, and the workers take other pipelines' runs in the meantime. Lowering the limit doesn't stop a run that is already going. It applies from the next run to start.

**Checked before it is saved.** When you create a connection or save an edit of one, Ferryman checks it first. A dialog shows that it connects (as a source, a destination or each) and what its credentials may do there: read the tables of its schema, and create tables in it. A check that fails stops the save and says why. Where a statement would grant what is missing, the dialog gives it. The form stays as you typed it.

Some rights can't be checked without changing the database. The dialog lists those as not checked. A right that only some pipelines need is a warning. In both cases, you decide whether to save. When every check passes, Ferryman saves the connection at once. After a save, the dialog stays open, saying so above its checks, until you close it. A check never creates a table, a schema or a row. An edit that would restart pipelines says which in the same dialog.

**Test** on the list runs the same checks on a saved connection. A connection that connects but lacks a right every pipeline needs therefore fails the test. A right only some pipelines need is a warning there too, and doesn't fail it. Only the web app runs this check before saving. The API still saves what it is sent ([API keys](#api-keys)), and offers the check as `POST /api/connections/check`.

**Pause and disable.** Anyone who may edit a connection can pause it, for a maintenance window, or disable it. Either way, no pipeline that reads or writes through it runs: no scheduled run, no retry and no run by hand. Runs already going finish. Runs already queued stay queued and start when the connection is back. You can still create pipelines on a paused connection, and they wait with the rest. You can't create any on a disabled one.

The pipelines keep their own status throughout, so one you had paused or disabled yourself stays that way when you resume or enable the connection. Pipelines that came due in the meantime are queued as soon as the connection is back, and start as its **Runs at once** allows. A held pipeline shows **Paused** or **Disabled** with the connection's name beside it. So does a [job](#jobs) with a step that uses the connection. A queued run that the connection holds shows the same in place of Queued.

![The Connections page: each connection with its role, connector, server and schema](./screenshots/connections.png)

![Choosing a new connection's role (source, destination or both) and its connector](./screenshots/connection-new.png)

![The PostgreSQL connection form](./screenshots/connection-postgres.png)

## Pipelines

![The Pipelines page: each pipeline's route, schedule and last run, with its actions](./screenshots/pipelines.png)

You can filter the list by name, by source connection and by destination connection, and the two together give the pipelines between one pair.

**New pipeline** opens a four-step wizard. It keeps your choices if you reload or step away:

1. **Route:** Choose the source connection, schema and table, and where the data lands: the destination schema (which you can create from here) and table. Some tables are shown but can't be picked: source tables that already have a pipeline on that connection, and destination tables another pipeline writes through any connection to that database. A pipeline can read and write one database, through a connection that is both or through two connections to it. It can't write the table it reads, so in that case the destination table name starts as `<schema>_<table>`. Ferryman compares names the way the database compares them. On SQL Server, `dbo.Orders` and `dbo.orders` are one table. On PostgreSQL, they are two. A Snowflake destination also asks how names are written, in upper snake case (`ORDER_ID`) or as in the source, and the default table name follows ([Writing to Snowflake](./connectors.md#writing-to-snowflake)).
2. **Columns & key:** The table's columns, the key and the columns to copy. If the source table has its own primary key, the wizard picks it for you. When the table declares other unique keys, **Key to use** offers each of them. On a view, or a table with no key, you tick the key columns yourself and accept that the database doesn't verify them, and someone whose role allows it can do the same in place of a table's own key ([keys and views](./connectors.md#keys-and-views)). Every column is copied unless you untick it (see [choosing the columns to copy](#choosing-the-columns-to-copy)).
3. **Behavior:** The read strategy, write mode, delete handling, and what happens if a column's type changes (see [when the source's columns change](./connectors.md#when-source-columns-change)). For `INCREMENTAL`, you also choose the cursor column and the rows per run (see [backfilling in parts](#backfilling-a-large-table-in-parts)). The wizard offers only valid combinations. It names each choice in words (**Full load**, **Soft delete**); this guide uses the names a [pipeline file](./files.md) and the API take (`FULL_LOAD`, `SOFT_DELETE`). The **lineage columns** come last, and each is off unless you turn it on. **Run that wrote each row** adds `_run_id`, and **When each row first arrived** adds `_first_seen_at` (see [what the options mean](./connectors.md#what-the-options-mean)).
4. **Schedule & review:** The schedule ([every N, a freshness target, set times of day or by hand](./index.md#how-it-works)), a time limit for each run, how a failed run is retried, and a summary. The time limit is 24 hours unless you set one. Unless you set otherwise, a failed run is retried 3 times, the first after 1 minute, with each wait twice the last. You can choose from no retries to 10, with the first after up to an hour, and no wait is over 24 hours. A pre-flight check connects to the source and runs the checks the first run would. Sometimes the destination would hold less than the source in a copied column (SQL Server's seventh fractional digit in PostgreSQL, a `numeric` with no declared scale in SQL Server). The check then lists the column, and Ferryman creates the pipeline only once you accept the loss. You can't create the pipeline until the check has finished, or has reported that it couldn't run ([when the destination holds less than the source](./connectors.md#when-the-destination-holds-less-than-the-source)).

![Wizard step 1, Route: source connection and table, destination connection and table](./screenshots/wizard-route.png)

![Wizard step 2, Columns & key: the table's columns, with its primary key picked](./screenshots/wizard-key.png)

![Wizard step 3, Behavior: read strategy, write mode and delete handling](./screenshots/wizard-behavior.png)

![Wizard step 4, Schedule & review: the schedule, the summary and a passed pre-flight check](./screenshots/wizard-schedule.png)

### Pipelines for several tables at once

Above the wizard, **Several tables** creates a pipeline for each of the tables you tick, in one pass:

1. **Route:** One source connection and schema, the tables you tick, and one destination connection and schema. A name filter narrows the list, and **Select all shown** ticks the tables the filter leaves. Tables that already have a pipeline are shown but can't be ticked. You can tick up to 200 tables in a pass.
2. **Behavior** and **Schedule:** You choose these once, for every table. For `INCREMENTAL`, the cursor is one column name for all the tables. The list shows how many of the ticked tables have each column.
3. **Review & create:** Every ticked table, the pipeline it gets and where it writes. Each is checked against the source the way a single pipeline is.

The tables share the source, the destination, the behavior and the schedule. Each table keeps its own primary key, its own destination table (named the way the single-pipeline wizard names it) and its own pipeline, named `<schema.table> → <destination connection>`. You can't change columns, keys or names here. Edit a pipeline afterwards, or create it on its own.

A table that can't take the shared setup is **left out**, with the reason beside it. Ferryman never gives it a different setup. A table is left out when:

- it has no primary key at the source, as no view has (make its pipeline by itself, where you can pick and accept a key);
- it doesn't have the cursor column;
- its destination table or pipeline name is already taken;
- the pre-flight check refuses it.

For a schema whose tables need different setups, make two passes. The tables done in the first pass can't be ticked in the second.

Ferryman creates each pipeline on its own, so one that fails doesn't stop the others, and **Retry failed** tries only the failed ones again. With a Fixed interval or Freshness SLA schedule, every pipeline's first run is queued as soon as the pipeline is created; with At set times, at the first set time. These runs start as workers are free, ahead of runs queued after them. To keep them from all loading one server at once, set **Runs at once** on its connection first. The review then says the most that go at a time.

You set up one pipeline at a time for a source whose streams are folders (Blob Storage), or that has read settings of its own (Cosmos DB).

A pipeline's page shows:

- where it reads and writes;
- its settings;
- row totals;
- when it runs next;
- the destination columns no longer in the source;
- the data loss accepted, and any loss a run found that nobody has accepted;
- its run history, charts of its last 30 successful runs, or its schema history: **View** switches between **Runs**, **Charts** and **Schema**.

The schema history lists what runs changed in the destination table ([when the source's columns change](./connectors.md#when-source-columns-change)), newest first: a row for each run that changed something, with every change it made, down to when the pipeline was created. **View run** opens that run in the run history. A change stays in the schema history after [run retention](./operations.md) has deleted its run, and the row then says the run is no longer kept. In the run history, a run that changed the table is marked **Schema changed**, and its opened row lists the changes.

![A pipeline's schema history: the runs that changed the destination table and what each changed, down to when the pipeline was created](./screenshots/pipeline-schema.png)

The charts:

- **Throughput** is the rows each run moved per second: the rows it read over the time it worked, from when a worker started it to when it finished. The wait for a worker is left out. **Trend** is the median of the 20 rated runs before each run, and shows once five runs have been rated. A run under 60% of its trend is marked as an **Anomaly**. A run that worked for less than five seconds is not rated: it is mostly connecting and preparing, whatever its rows. Nor is a run that read no rows. The rated runs a trend is made of are found however far back they are, so a pipeline whose runs mostly read nothing still shows one.
- **Timing** is where each run's time went: **Queued** (waiting for a worker, from when the run was due), **Read** (getting rows from the source), **Staging** (writing them to the destination's staging) and **Merge**. Connecting and preparing the destination's table are in none of them. The bar across the top of the charts, **Average share of a run's time**, is each one's share over those runs. Snowflake uploads staged rows as files and loads them into its table as the merge begins, so that load shows under Merge.
- **Rows per run** is the rows each run read, inserted, updated and deleted.

![A pipeline's charts: Throughput with its trend, Timing with each stage's share, and Rows per run](./screenshots/pipeline-charts.png)

When the latest rated run is an anomaly, the page says so above its settings, with how far under the trend it was and the stage most of the extra time went to. A pipeline is compared only with its own earlier runs, so a table that grows slowly moves its trend with it.

Its actions:

| Action | What it does |
|---|---|
| Run now | Queues a run at once, whatever the schedule. If a retry is waiting out its backoff, it is canceled in favor of this run. |
| Pause / Resume | Stops or restarts the schedule. Pausing also cancels what the schedule had queued and no worker has started: a retry waiting out its backoff, or the next part of a capped read. You can still run a paused pipeline by hand, unless [a job run is holding its step](#jobs) for it. |
| Disable / Enable | A hard stop: no schedule and no manual runs. A run already queued is canceled when a worker picks it up. |
| Restart from… | For `INCREMENTAL`, `CDC` and `CHANGE_TRACKING` only. The next run reads from the beginning (a `CDC` or `CHANGE_TRACKING` pipeline takes a new snapshot). For `INCREMENTAL`, it can instead read from the watermark a past successful run left, rather than from where the last run stopped. The latest 20 watermarks are listed, each once and as stored. You can optionally have it run at once. The restart shows on the page until a run succeeds, and you can cancel it until then. Rows already in the destination are matched on the primary key, so nothing is duplicated, and nothing is emptied first. You can't restart while a run is in progress. A retry waiting out its backoff is canceled instead. |
| Edit | Changes the name, description, behavior (read strategy, write mode, delete handling, what happens if a column's type changes, and the lineage columns), key, cursor, the columns copied, rows per run, schedule, time limit and retries, and a SQL Server destination's [lock](./connectors.md#writing-to-sql-server). A retry already queued keeps the wait it was given. If the latest run failed for good, raising the retries retries it. You can't change the source table or the destination. You can't change behavior, the key, the cursor or the columns copied while a run is in progress (a retry waiting out its backoff is canceled instead). You can't change the read strategy or cursor column while a restart from a past watermark is pending. Changing the read strategy, key or cursor needs the table's columns. Those three stay as saved until the columns have loaded (or if they couldn't be), and for a role without "Browse tables and schemas through a connection's credentials, and create schemas". Everything else can still change. `CDC` is offered only for a table that has a change feed, which for Blob Storage means a Delta table. |
| Delete | Removes the pipeline and its history, and optionally drops the destination table too. If it couldn't clean something up (its CDC replication slot, its staging table), a message names it and stays until you close it. |

![A pipeline's page: its route and settings, row totals, next run and its run history](./screenshots/pipeline-detail.png)

### Choosing the columns to copy

On the **Columns & key** step, and when you edit a pipeline, each column has a **Copy** box:

- The primary key and, for `INCREMENTAL`, the cursor column are always copied. Writes are matched on the key, and the cursor is how a run knows where it got to.
- While every box is ticked, the pipeline copies every column, including any the source table adds later.
- Once you untick one, it copies only the ticked columns. A column the source adds later isn't copied until you tick it in the pipeline's edit form, which shows it unticked.
- For a PostgreSQL source, table reads select only the copied columns. Other sources, and CDC changes, carry whole rows, and Ferryman drops the rest before staging them.
- Ferryman doesn't create a column you leave out in the destination. If the destination table already has it, it stays, and the rows already there keep their values in it. Rows updated from then on leave it as it is, new rows have no value in it, and a `REPLACE` empties it.
- When you tick a column that was left out, Ferryman copies it from the next run, into the rows each run writes. Under `MERGE`, the edit form offers to restart from the beginning after saving, so the rows already copied get it too. A `FULL_LOAD` pipeline reads every row on each run, so it doesn't need a restart. `APPEND` never rewrites a row it already has, so those rows stay without it.
- If the source has the column as NOT NULL, the destination column stays nullable while rows without a value remain, and becomes NOT NULL on the first run after they are filled.
- JSON read whole, as one `payload` column, has no **Copy** boxes. Every column is copied.

### Backfilling a large table in parts

An `INCREMENTAL` pipeline reads everything past its watermark in one run, so its first run reads the whole table. On a large table, a dropped connection late in that run means starting again. **Rows per run** caps each run:

- A run stops after that many rows, merges them into the destination table and succeeds like any other run.
- The next run is queued at once, whatever the schedule (even for a `MANUAL` pipeline), and starts where the last one stopped. A failed run is retried from the last part that succeeded, so a lost connection costs one part.
- The pipeline's page says **Backfilling** with the rows read so far, and its next run is **Next part of the backfill**. A run that reads fewer rows than the cap ends the backfill, and the schedule takes over again.
- Every run is capped, not only the first. Catching up after a long pause is read in parts too.
- Pause the pipeline to stop between parts. Each part's rows are in the destination as soon as it succeeds, so the table fills while the backfill runs.
- Clearing **Rows per run** or changing the key during a backfill, or using **Restart from…** on one of its parts, doesn't skip any rows. The next run reads again from the cursor value the part stopped at.

A folder of files (Blob Storage, S3) can also be capped by files, with **Files per run** among its file settings ([connectors](./connectors.md)). It works the same way: the next run is queued at once, and the page says **Backfilling**. So can a Cosmos DB container's `CDC` read, by documents, with **Documents per run**.

A capped read goes in cursor order, then primary key order. Add an index on the cursor column then the key (`(updated_at, id)`). Without it, each part sorts the rest of the table. See [known limits](./limits.md).

## Jobs

A **job** runs several steps in a set order, on one schedule: load these tables, then those, then rebuild what is made from them. Each step starts when the one before it has succeeded, or together with it when you set it to run beside it. If a step fails or is canceled, the job stops there and the steps after it don't run.

A step is one of two things:

- **A pipeline.** The job starts a run of it and waits for the run to end. The pipeline keeps its own retries, so the step fails only when the pipeline has none left, or stops on a configuration error.
- **SQL**, run on a destination connection: PostgreSQL, SQL Server or Snowflake. Use it for what comes after a load, such as rebuilding a summary table from the tables the earlier steps wrote.

Under **Jobs**, **New job** takes a name, the steps and a schedule. A job holds up to 50 steps.

- A pipeline can be a step when its schedule is **Manual** and it is in no other job, because the job is what starts it. While it is a step, it can't be given a schedule of its own or be deleted; take it out of the job first. **Run now** on the pipeline still works, except while a job run is at its step and has still to run it: a run of it is queued, a retry is waiting, or the pipeline is paused and the job run is holding the step for it. Resume the pipeline, or cancel the job run, to run the pipeline by hand.
- Every step after the first has a switch, **Run beside step N**, that starts it together with the step above it instead of after it. Steps joined this way run side by side: load five tables at once, then rebuild what is made from them. The step after them starts when every one of them has succeeded. If one of them fails or is canceled, the others still finish what they are doing, and then the job stops: failed if any of them failed, canceled otherwise.
- A pipeline with a row cap (**Rows per run**) is read to the end as one step: the job runs it part after part, and starts the next step only when a run has read everything.
- A job's schedule is a fixed interval, set times of day, or manual. It can't be SLA-driven.
- A job runs one run at a time. A time that comes while a run is still going runs once, as soon as that run ends.
- An edit changes the job's next run. A run under way keeps the steps it started with, and the history shows what each run ran.

A job's page draws its steps as a flow, left to right, in the same cards and lines as Data flow: a column for each step, steps that run side by side stacked in one column, and a line from each step to every step that waits for it. Above it the page says how the last run went, when the next one is, how long a run usually takes (the middle of its latest successful runs) and how its latest runs ended. **View** switches the flow for **Steps**, the same steps as a numbered list with each SQL step's text, its connection and its retries; **Diagram** goes back. The choice stays in the address, so a link keeps it. Below are the schedule and the job's runs. Pausing a job stops its schedule: a run under way carries on, and **Run now** still works.

### A job run

Each run has a page of its own, opened from the job's list of runs. It shows the same flow with each step's status, its rows and how long it took (the lines into a step running now move, and those into a step the run has not reached are dotted), and under it each step's attempts: when each started, how long it took, the rows it read and wrote or the rows its SQL affected, and a failed attempt's error. A pipeline step links to its runs on the Runs page. A SQL step's error is the database's own words, which can quote a row, so it is shown only to someone who may use the step's connection.

- **Cancel run** cancels the step the run is on and every step running beside it. No later step starts.
- **Retry from failed step** is offered on a run that failed or was canceled. It starts a new run of the job as it is now, beginning at the step the old run stopped at. The steps before it are left out, and so are that step and the steps beside it if they had already finished. Fix what failed first: an edited SQL step runs with its new text. Only the job's latest run can be retried, and only while the job still has the same steps in the same order. A SQL step is told by its name, so a job with two SQL steps of one name can't be retried this way. Otherwise use **Run from step**.
- **Run from step**, on the job's page, starts a run at the step you choose and leaves out the steps before it. Steps that run side by side start together, so a run starts at the first of them.

A step a run leaves out shows as **Left out**. A step the run has not reached yet shows as **Not started**, and one it ended without starting as **Not run**.

### When a step has to wait

- A **paused pipeline** holds its step. The run waits there until the pipeline is resumed, then carries on; steps beside it still run, and no later step starts. If a step beside it fails or is canceled, the job stops without waiting for the resume. The held step then shows as **Not run** if it had not started, and as **Canceled** if the pause had canceled a queued run or retry of it. This holds whether the pipeline was paused before its step came, while its run was queued and no worker had started it, or while a retry of it was waiting: that run starts after the resume.
- A **disabled pipeline** fails the job run when its step comes.
- A paused or disabled **connection** holds every job with a step that uses it: a pipeline step that reads or writes through it, or a SQL step that runs on it. The job starts no run, on its schedule or by hand, until the connection is back. Its page and the Jobs list show **Paused** or **Disabled** with the connection's name, and **Run now**, **Run from step** and a retry say why they can't start. The job keeps its own status, so one you paused yourself stays paused. A scheduled job that came due in the meantime runs once when the connection is back.
- A run already going when the connection is paused or disabled carries on, and waits at the step that uses it until the connection is back. If a step beside that one fails or is canceled, the job stops without waiting.
- Editing a pipeline, restarting it or moving its connection while its step waits for a retry does not end the job run: the attempt is queued again at once.

A step that is waiting this way says what it waits on, and the run shows as **Waiting**. A run that has waited longer than an hour (`FERRYMAN_JOB_WAITING_ALERT_SECONDS`) sends an alert, once. A scheduled job starts no new run while one waits.

### SQL steps

A SQL step sends its text to the database as written, apart from the [parameters](#parameters) it names, with the connection's own sign-in, so it may do whatever that sign-in may. Treat the permission to write one as the permission to run anything on those databases.

- **Who may write one.** Adding a SQL step, or changing its SQL or its connection, needs the permission `jobs:sql` and the use of the connection. Only Admin has it among the built-in roles, and an API key can't be given it. Without it you can still reorder, remove and run SQL steps that exist, and lower their retries. Raising a step's retries needs it, since that runs someone else's SQL more often than its author allowed.
- **Who can read it.** Anyone who may view jobs can read a step's SQL. The audit log keeps the text each time a job is created or changed.
- **One transaction, where the database has one.** PostgreSQL and SQL Server run the whole text in one transaction, committed at the end, so a failure part way leaves nothing behind. Snowflake commits each DDL statement (`CREATE`, `ALTER`, `DROP`) by itself, whatever transaction it is in.
- **A name without its schema.** On Snowflake it is in the connection's schema (`PUBLIC` when the connection names none). If that schema doesn't exist yet, the step has no schema to fall back on, and its SQL must name one or create it. On PostgreSQL and SQL Server it is wherever the sign-in's own default puts it (`public` and `dbo` unless the database says otherwise), whatever schema the connection names: write the schema when it matters.
- **Retries are off unless you turn them on.** Nothing dedups what free SQL writes, so Ferryman runs a failed SQL step again only if you give the step retries. Give it retries when running the SQL twice is safe. An error the same SQL would meet again (its syntax, a missing table, a refused permission, a broken constraint) is never retried.
- **Time limit.** A SQL step is stopped at `FERRYMAN_RUN_TIMEOUT_SECONDS`, as a run is, and its statement is canceled.
- **Not on Ferryman's own database server.** A SQL step is refused on the server that holds Ferryman's tables.

A connection with SQL steps can't be deleted, or stop being a destination, until the steps are gone.

### Parameters

::: v-pre

A SQL step's text can name a value in double braces, and the run fills it in:

```sql
DELETE FROM marts.sales_summary WHERE day = {{ params.day }};

INSERT INTO marts.load_log (job_run, rows_loaded, loaded_until)
VALUES ({{ run.id }}, {{ steps["daily_sales"].rows_written }}, {{ steps["daily_sales"].watermark_after }});
```

A value never becomes part of the text. Ferryman hands it to the database apart from your SQL, held on the session, and puts in its place an expression that reads it, typed. So a parameter is only ever a value. It can't be a table's or a column's name or a piece of SQL, and nothing a value holds, a quote included, changes what the statement does. Write a parameter bare, never inside quotes: inside a string it is not replaced by its value.

There are three kinds.

- **The run's own:** `{{ run.id }}` (text), `{{ run.scheduled_for }}` (the time the schedule set for it; NULL for a run started by hand) and `{{ run.started_at }}` (when the run was queued). Both times are a date and time.
- **The job's parameters:** `{{ params.name }}`, defined on the job's form under **Parameters**, each with a name, a type and a default. A job holds up to 20.
- **What an earlier step produced:** `{{ steps["Step name"].value }}`, by the step's name: a pipeline's name, or the name you gave a SQL step. A step whose name is shared with another step, or has a `"` or `}}` in it, can't be named this way: rename it first.
  - A pipeline step has `rows_read`, `rows_written`, `rows_inserted`, `rows_updated` and `rows_deleted` (whole numbers), `started_at` and `completed_at` (date and time), and `watermark_before` and `watermark_after` (text): where an `INCREMENTAL` read began and ended. A count the destination didn't report, and a watermark of a pipeline that has none, is NULL. A watermark is text whatever its column's type: cast it in your SQL. When a step took several runs, as a pipeline with **Rows per run** does, the counts are their sum and the times and watermarks span them all.
  - A SQL step has `rows_affected`, `started_at` and `completed_at`.
  - The step must have finished before yours starts: one above it, never one it runs beside. Two steps with one name can't be told apart, so neither can be named.

| Type | Written as | PostgreSQL | SQL Server | Snowflake |
| --- | --- | --- | --- | --- |
| Text | anything | `text` | `nvarchar(4000)` | `VARCHAR` |
| Whole number | `30` | `bigint` | `bigint` | `BIGINT` |
| Number | `0.25` | `numeric` | `decimal(38, 10)` | `NUMBER(38, 10)` |
| Date | `2026-01-31` | `date` | `date` | `DATE` |
| Date and time | `2026-01-31T08:00:00Z` | `timestamptz` | `datetimeoffset` | `TIMESTAMP_TZ` |
| True or false | `true`, `false` | `boolean` | `bit` | `BOOLEAN` |

A date and time must say its zone and is kept in UTC. A number holds up to 28 digits before the decimal point and 10 after. An empty default is NULL.

- **What a step can use is listed on the form.** Under a SQL step's text, **Available parameters** opens every value that step can use, each written as you would type it.
- **Checked when the job is saved.** A name that isn't there (a parameter the job doesn't define, a step it doesn't have, a value that step doesn't produce) is refused with the step and the name. Only braces that begin with `run`, `params` or `steps` are read as a parameter; any others in your SQL are sent as they are.
- **A value for one run.** **Run now** and **Run from step** ask for the job's parameters, each starting at its default, and the API's `POST /jobs/{id}/runs` takes them as `parameters`. A scheduled run has the defaults. A value that isn't one of its type is refused before the run starts.
- **Who may do what.** Defining a job's parameters, or changing one's name, type or default, needs `jobs:sql`, as writing the SQL does. Giving a run other values needs only `jobs:operate`: whoever may run the job chooses which rows its SQL acts on, never what the SQL is. If that is too much for a parameter, write the value into the SQL instead.
- **Where values show.** A job run's page lists the values it was queued with, and each SQL step's attempt the values it ran with, to anyone who may view jobs. Don't put a secret in one. The audit log keeps a job's parameter definitions, and for a run only which parameters were given a value, never the values.
- **A retry keeps the run's values.** **Retry from failed step** runs with the values the failed run had, and with what the steps it leaves out produced in that run. **Run from step** is refused when a step it would run names a value of a step it would leave out.
- **A renamed step.** A step is named by its name. Renaming a SQL step that another names is refused at the save. Renaming a pipeline is not checked against jobs: **Run now** is then refused with the reason, and a scheduled run stops at the SQL step with a config error. Put the new name in the SQL.
- **SQL that builds SQL.** A value is safe as a value. If your own SQL builds a statement from it (`EXECUTE format(...)`, `sp_executesql`, `EXECUTE IMMEDIATE`), what that statement does with it is yours to guard.

:::

See [known limits](./limits.md) for what a SQL step can't do.

## Catalog

**Catalog** shows the tables your pipelines write, and what each holds now. It shows metadata only, never a row:

- **The tree** lists each kind of database that has a destination connection (PostgreSQL, SQL Server, Snowflake, Azure Blob Storage), its connections, and the schemas or containers and tables its pipelines write. The list of tables comes from Ferryman's own records, not from the destination. A table no pipeline writes (another team's, or one kept when its pipeline was deleted) isn't shown.
- **The details** beside the tree show the level you choose, with the levels above it as links back up (**warehouse / dst / orders**):
  - For a connection: its server and the tables its pipelines write, each with its pipeline.
  - For a schema: its tables.
  - For a table: its figures across the top, then its columns (type, whether nulls are allowed, its primary key), its estimated rows and size, the pipeline writing it and how its last run went, and at the foot, where that pipeline reads. Under the columns, **Schema changes** lists the latest 10 changes its pipeline's runs made to the table, newest first, as the pipeline's [schema history](#pipelines) does: **View run** opens that run on the pipeline's page, and a longer history links to all of it there. It shows only to someone who may view runs.

  Each type is shown by the name its database uses: PostgreSQL's short names (`varchar(20)`, `timestamptz`), SQL Server's as declared (`nvarchar(10)`, `numeric(10,2)`), and a Delta table's own (`long`, `array<integer>`). A table is read from the destination only when you open it. A table whose pipeline hasn't run yet is **Not made yet**.
- **Row counts and sizes** are the database's own estimates (PostgreSQL's statistics, SQL Server's partition counts), not a count of the table. A table that was never analyzed has none. SQL Server shows no size, because that needs a permission a destination's login seldom has. A Delta table shows neither.
- **Who sees it:** Anyone who may both use connections and view pipelines. A restricted connection you can't use is still listed, marked **Restricted**, with the names of the tables its pipelines write. Ferryman doesn't read those tables from the destination for you, so you see no columns, rows or size.
- **Refresh and filter:** **Refresh** on a table reads its rows, size and columns again, so you can see a run's changes without reloading the page. On a destination or schema, it reads which tables its pipelines write. **Table name contains** narrows the tables.

![The Catalog: a destination's schemas and tables, one table's columns, its schema changes and the pipeline writing it](./screenshots/catalog.png)

## Data flow

**Data flow**, under Monitoring, is a lineage diagram of where data moves: from the tables pipelines read, through the pipelines, to the tables they write.

- **The figures over it** count what it shows: the pipelines in the window, the rows they read, how many are failing (and which), and the connections they read from and write to.

- **First, connections:** Every connection pipelines read from is on the left, joined by a line to every connection they write to on the right. Each card says how many pipelines use the connection, how many of them are failing, and the rows they read. A connection that is both a source and a destination has a card on each side. Choose one to see its tables and the pipelines between them. **All connections** goes back.
- **Then, tables and pipelines:** The tables the connection's pipelines read, the pipelines, and the tables they write. A pipeline's card gives its status in words (Succeeded, Failed, Config error, Queued, Running, Canceled, Paused, Disabled, No runs yet) and its rows and runs. Its name opens the pipeline. A pipeline that is a job's step names its job, which is what runs it; a job's SQL steps are not drawn.
- **Rows** are those read by successful runs in the window (**Window**: 24 hours, 7 days or 30 days). A failed run's rows aren't counted, because its retry reads them again. A full load reads its whole table on every run, so its count stays high when nothing changed.
- **Status at a glance:** Beside the status is a dot in its color (green succeeded, red failed or config error, amber paused, blue queued or running, gray disabled, canceled or no runs yet). A failing pipeline's card is outlined in red and its lines are dashed red. A pipeline running now is outlined in blue, and the dashes of its lines move toward where the data goes. Every line ends in an arrowhead at the card the data goes to. A name too long for its card is cut; point at it, or move to it with the keyboard, to read it whole.
- **Following a path:** Point at or focus a card to light it and everything upstream and downstream of it; the other cards go flat and the other lines fade.
- **View: Table** lists every pipeline shown, with where it reads and writes, its status, its job if it is a step of one, its successful runs and rows. **Diagram** goes back. The choice stays in the address, so a link keeps it. On a phone, the table shows instead of the diagram. The round arrow reloads the flow.
- **Run history:** When [run retention](./operations.md) has removed runs inside the window, or the deployment is younger than the window, a line under the diagram (or table) says when the run history that was kept starts. Retention keeps each pipeline's latest run whatever its age, and those runs are counted. Rows that other runs moved before that date may be missing.
- **Who sees it:** Anyone who may view pipelines.

![Data flow: a connection's tables, the pipelines between them, their status and the rows they moved](./screenshots/data-flow.png)

## Runs

**Runs** lists every run, newest first. You can filter it by pipeline and status: Running is a run under way at any stage, a queued one included, and Failed is one that stopped on an error of either kind. **From** and **To** keep the runs queued on those days, both days included, by your browser's clock; either can be left empty, and the x beside a chosen day clears it. A pipeline's own list of runs has the same filters. The filters and the page are in the address, so you can bookmark a filtered view or send it to someone, and Back returns to it.

- A run in progress shows its stage and a live count of rows read.
- A run that a job started names the job in the **Job** column, and its details say so too. Both link to the job run. A job run's page links back here, to that run's steps alone.
- A failed run leads with its error and says whether another attempt is coming. The full traceback is one click away.
- A queued run held back by a connection's **Runs at once** says so. It names the connection only if you may view pipelines.
- A run's details list what it changed in the destination table: columns added, widened, converted or kept, and columns no longer in the source.

You can cancel a run while it is queued or running. Ferryman interrupts the database call the run is in within a heartbeat (`FERRYMAN_WORKER_HEARTBEAT_SECONDS`). On PostgreSQL and SQL Server, that rolls back a merge under way. A Delta table's commit already under way still completes.

A `CONFIG_ERROR` means the pipeline or a connection needs fixing. Ferryman never retries it.

![The Runs page, with a failed run opened to show its error](./screenshots/runs.png)

## Alerts

Under **Alerts**, an admin adds webhook channels. Every enabled channel gets an alert for:

- a pipeline whose run **failed for good**: a configuration error, a failure with no retry left, or any failure on a paused or disabled pipeline;
- that pipeline **recovering**, at its next successful run;
- a **job** whose run failed, and its recovering at its next successful run. A pipeline that fails as a job's step sends no alert of its own: the job's alert names the step;
- a **job run** that has waited more than an hour on something only a person can end: a paused pipeline, or a paused or disabled connection;
- an `SLA_DRIVEN` pipeline whose data is older than its SLA (plus a grace of 5%, at least a minute), and its data being fresh again. The age counts from its last successful run, or from when it was last resumed, enabled or switched to `SLA_DRIVEN` if that is later. So a pipeline that comes back from a long pause gets a full SLA period before it counts as late;
- an **API key** two weeks from expiring.

A pipeline that keeps failing sends one alert, and no more until it recovers. An alert carries only the last line of the error. It leaves out the traceback, which can hold row values. It links to the pipeline, or to the job run, when `FERRYMAN_PUBLIC_URL` is set.

There are two formats. **Slack** posts `{"text": …}`, which Slack and Mattermost incoming webhooks accept. **JSON** posts the whole event, for a receiver of your own (Microsoft Teams workflows need one).

URLs must be `https://`. They may not resolve to a link-local address or to Ferryman's own database server. Ferryman checks this again before every send, and sends to the address it checked. It doesn't follow redirects. A channel's **Send a test alert** button posts one at once. The button is disabled while the channel is turned off, and the API refuses a test alert then too.

The scheduler sends alerts in order for each pipeline (a recovery waits behind its failure). It retries a timeout, HTTP 408, 429 or 5xx with backoff for about an hour, and gives up at once on any other answer. A `Retry-After` on a 429 or 503 holds back every alert queued for that channel without spending their attempts. The page lists every attempt.

![The Alerts page: a Slack webhook channel](./screenshots/alerts.png)

## Processes

**Processes**, under Monitoring, lists each scheduler and worker the deployment is running, so you can see that Ferryman itself is alive and keeping up without opening another tool. It needs the permission `processes:view`, which Admin has and a custom role or an API key can be given.

- **Each process** reports itself to the database every few seconds, and the page reads those reports. A row shows the process's name (a worker's is its `FERRYMAN_WORKER_ID`, a scheduler's its host name), with a badge before it that is a green up arrow while the process is running and a red down arrow once it is not responding, when it was last seen, how long it has been running, and its version.
- **Memory and CPU** are each process's own, as of its last heartbeat: the memory it holds, and the CPU it used since the heartbeat before as a share of one core, so a process busy on several threads can show more than 100%. They are not the container's: the page doesn't know the pod's limit, and shows no history.
- **A scheduler's row** says when its last tick finished and how long it took, and counts the ticks that have failed since it started. With several schedulers, each has a row of its own.
- **A worker's row** names the run or the job's SQL step it holds, with its status and when it started, or says it is idle. Each run is shown on the worker that claimed it, even when two workers were started with the same `FERRYMAN_WORKER_ID`.
- **Not responding** means the process has missed three heartbeats in a row (90 seconds with the default `FERRYMAN_WORKER_HEARTBEAT_SECONDS`), or has been silent for `FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS` if that is sooner. A worker that went silent still holds its run until the scheduler takes the run back, after `FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS`, and its row says so. A process that stops cleanly leaves the list at once. One that went silent stays for a day.
- **The figures above the list** count the schedulers and workers that respond, the runs and SQL steps waiting for a worker with how long the oldest has waited, and the alerts not yet sent. A run waiting out a retry's delay, or held back by a connection's limit or pause, is not waiting for a worker and is not counted.
- **Queue wait** charts how long pipeline runs waited for a worker in each of the last 24 hours, by the hour a worker took them: the typical wait (the median) and the longest. A wait that keeps growing means the workers are not keeping up, and more workers would help. The wait is counted from when a run was due, so a retry's delay is not in it. Time a run was held back by a connection's pause or limit is, because a finished run no longer says what it waited on. SQL steps are not counted.
- **When no scheduler responds**, the page says so above everything else: with none running, nothing is scheduled or retried and no alert is sent until one is back. It says the same when no worker responds. A process that can't write its report to the database shows as not responding though it may still be working.

The page asks again every five seconds while it is open, and for the queue wait once a minute.

![The Processes page: a scheduler and a worker, both responding, under the queue wait of the last day](./screenshots/processes.png)

It has limits. It is read from the database through the API, so it can't tell you that the API or the database is down: the page just fails to load. It shows each process's memory and CPU now, but not against the container's limit and not over time (only the queue wait has a history), and it doesn't show CPU throttling, restarts or OOM kills, which only the platform running the containers can see. And nothing here sends an alert when a process dies. Keep the platform's own monitoring, or the [Prometheus alerts](./deployment#metrics), for that.

## Organization

A deployment is one organization. Everyone who signs in works in it, and every connection, pipeline, job, role, team, alert channel and API key belongs to it. Its name shows in the sidebar, and whoever holds the permission renames it under **Organization**. There is nothing to create or switch between. Inside it, [teams](#teams) decide who can use which connections. Groups that must not see each other's work at all run separate deployments.

**Cloud credentials** are the organization's sign-ins to Azure and AWS. You set them up once under **Organization**, and connections can then sign in with one instead of a database password. A Postgres, Azure SQL, Azure Blob Storage or Azure Cosmos DB connection can sign in with one (**Sign in with: Cloud credential**). Azure Database for PostgreSQL, Azure SQL, Blob Storage and Cosmos DB sign in through Microsoft Entra, and RDS or Aurora PostgreSQL through IAM database authentication. [Cloud sign-in](./cloud-sign-in.md) covers setting up each cloud and checking it end to end.

- **Azure:** a Microsoft Entra service principal, as its directory (tenant) ID or domain, the app registration's client ID, and a client secret.
- **AWS:** an IAM access key ID and secret access key, a region, and optionally a role to assume.
- Ferryman stores the secret encrypted, like a connection's password, and never shows it again. If you change the client or access key ID, you need to enter the secret again.
- **Test sign-in** signs in right away and shows the identity it signed in as: the app and directory (from a token for Azure Resource Manager, which any service principal can get), or the AWS ARN (from STS `GetCallerIdentity`, after assuming the role when one is set).
- A new credential is for admins only. An admin can open it to chosen roles, or to every role that can create connections. Managing credentials needs the `cloud_credentials` permissions (Admin only by default). An API key can never hold them.
- Only the public clouds are supported. The Azure Government, Azure China and AWS GovCloud sign-in hosts aren't.
- **On a connection:** Ferryman asks the cloud for a token for each connection it opens (a run, a test, a table list) and signs in with it, so nothing on the connection expires. The token is the password for Postgres, an access token with no user for Azure SQL, and a bearer token for Blob Storage and Cosmos DB. The connection must be encrypted: Postgres SSL mode `require` or stricter, and Azure SQL Encrypt `yes` with the certificate checked. Blob Storage and Cosmos DB are always HTTPS. An Azure token goes only to Azure's own hosts (`.postgres.database.azure.com`, `.database.windows.net`, `<account>.blob.core.windows.net`, `<account>.documents.azure.com`). A connection signs in with a password (or SAS token, or account key) or with a credential, never both. Switching to a credential deletes its stored password, SAS token or key.
- You need the right to use a credential to give it to a connection, or to change the host, port, user or any other setting of a connection that has one. Renaming the connection doesn't need it. You can't delete a credential that a connection uses.
- When a cloud refuses the sign-in, the run fails (Failed, retried), as it does when a database is unreachable. It isn't a configuration error, because a secret renewed in the cloud fixes it.

**Secret stores** are the organization's key vaults. A connection can read its password from one by name, each time it connects, so the password never has to be stored in Ferryman. [Secret stores](./secret-stores.md) covers adding one and naming a secret on a connection.

![The Organization page: its name and the cloud credentials](./screenshots/organization.png)

![A new Azure cloud credential](./screenshots/cloud-credential-new.png)

## Users, roles and the audit log

Two roles are built in. **Admin** may do everything. **Member** may view, create, edit and operate pipelines and jobs, view and use connections, and view runs, but not write a job's SQL steps or use other columns in place of a key a source table declares. Admins can define **custom roles** from individual permissions (the role editor shows each in plain words) and give them to users. You can delete a custom role once no user has it. You can't grant a permission you don't hold, and only an Admin can make someone an Admin or reset the password of, change the role of or delete one. You also can't reset the password of, change the role of or delete a user whose role allows more than yours.

### Teams

A role says what someone may do. A **team** says to which connections. **Teams**, under Access, lists the organization's teams. A team has a name, a description and members, and a user can be in several. A team does nothing by itself: it starts to matter when you restrict a [connection](#connections) or a [cloud credential](#organization) to it. From then on only admins and the team's members can use that connection, and change or run the pipelines on it. What a member may do there is still their role's: a team never adds a permission.

Because joining a team hands over everything restricted to it, only an admin or someone already in the team can add a member, themselves included. Anyone who may edit teams can take a member out. For the same reason you can't reset the password of, change the role of or delete a user who is in a team you are not in, unless you are an admin. A team can be deleted once no connection or cloud credential is restricted to it. Someone removed from the organization leaves its teams.

Seeing and managing teams are permissions of their own (`teams:view`, `teams:create`, `teams:update`, `teams:delete`), which Admin has and which a custom role can be given. An API key is never in a team: it uses a restricted connection only when the key lists it.

With [single sign-on](./deployment.md#single-sign-on) set up, the sign-in page offers the organization's identity provider, and a user signs in there when their email matches. You still add a user here first, with a role and a password. If the deployment allows password sign-in for only a few accounts, everyone else's password is kept, but they can't sign in with it. The audit log's sign-in events say which way each was made (a password or single sign-on).

Anyone signed in can change their own password with **Change password**, in the account menu that opens from their email at the foot of the sidebar. It asks for the current password. It then signs you out everywhere, this session included, and you sign in again with the new password. Wrong current passwords count toward the sign-in limit below. An admin can't reset their own password from the Users page, because that page doesn't ask for the current one.

Resetting a user's password signs them out everywhere. The API keys a user created keep working after you delete the user or reset their password. Both dialogs name those keys and link to them.

The **audit log** records who did what to which object: sign-ins, and every change to connections, pipelines, runs, users, roles, teams, alert channels, API keys, cloud credentials and the organization's name. Updates record which fields changed, never their values; a team's also records who joined and who left. Reads and failed sign-ins are not recorded. Every event names what it was about, as it was called when it happened, so a renamed or deleted object still reads as it did. A run is named for its pipeline and a job run for its job. You can filter the log by area, by who acted, by part of the target's name and by a range of days, **From** and **To**, as the Runs page is. A pipeline, connection, job, role or team that still exists is linked to its page; a run links to its pipeline, and a job run to that run. **Download CSV** saves every event the filters match (the newest 10,000 at most; narrow the dates for more).

You sign in with an email and password. An email's case and surrounding spaces don't matter: `Ann@Example.com` and `ann@example.com` are one user. After 5 failed attempts for one email from one address, further attempts are refused for 15 minutes.

![The Users page](./screenshots/users.png)

![The Roles page: the built-in roles and a custom one](./screenshots/roles.png)

![Editing a custom role: its permissions in plain words](./screenshots/role-edit.png)

![The audit log](./screenshots/audit.png)

## API keys

Scripts and CI call the API with an API key. So does the `ferryman` command, which writes the connections and pipelines out [as files](./files.md). Under **API keys**, choose a name, the permissions the key gets and when it expires (1 to 365 days, 90 by default). Ferryman shows the key once and stores only its SHA-256.

- **It belongs to the organization**, not to the person who created it, so automation keeps working after that person leaves. The list shows who created each key and can be filtered by creator.
- **Its permissions are its own**, fixed when it is created. A key never gets more than its creator holds. It also never gets permissions to manage users, roles, other keys, the organization or cloud credentials, so a leaked key can't leave access behind once revoked.
- **Rotate** gives a key a new secret and a new expiry under the same name and permissions. The old secret stops working at once, so update everything that uses it.
- **Revoke** deletes the key, and it stops working at once.
- **Expiry:** The page marks a key two weeks before it expires, and Ferryman sends the alert channels one alert. A key made to last two weeks or less is meant to be short-lived, so it never warns.
- **Restricted connections:** A key can use a restricted connection only if the connection was listed when the key was made. Only connections the key's maker can use may be listed. A connection joins the key's list when the key itself creates it restricted, or restricts it while the key may use it. This is because the key gave the credentials or could use them already. Unrestricted connections don't need listing. Rotating a key keeps the list, minus any connection deleted since and any that the person rotating it may not use.
- **Allowed addresses:** You can limit a key to addresses and ranges (`203.0.113.0/24`, one per line). From anywhere else it gets `403`. With an empty list, it works from any address. Unlike the key's permissions, the list can be changed later, with the key's **Edit addresses** button, by anyone who could make the key. The address is the client's, as forwarded by the proxies in `FERRYMAN_TRUSTED_PROXIES`.
- **Rate limit:** Each key may make `FERRYMAN_API_KEY_RATE_LIMIT` requests a minute (600 by default). Past that it gets `429` with `Retry-After`.
- **Audit:** The audit log records what a key does as "API key &lt;name&gt;".

![The API keys page](./screenshots/api-keys.png)

![A new API key: its expiry, permissions and allowed addresses](./screenshots/api-key-new.png)

Send the key in an `Authorization` header. Through the web app the API is under `/api`:

```bash
curl -H "Authorization: Bearer drk_…" https://ferryman.example.com/api/pipelines
curl -X POST -H "Authorization: Bearer drk_…" https://ferryman.example.com/api/pipelines/<pipeline id>/runs
```

Starting a run answers with the run, including its `id`. Read it again at `/api/runs/<run id>` until its `status` is `SUCCEEDED`, `FAILED`, `CANCELED` or `CONFIG_ERROR`. The run lists (`/api/runs`, `/api/pipelines/<pipeline id>/runs`) take `queued_after`, `queued_before` and `status`. The two times are ISO 8601, UTC when no offset is given, and cover from the first up to, but not including, the second. `status` may be repeated. They also take `min_rows`, for runs that read at least that many rows, and `min_seconds`, for runs that worked at least that long from start to finish.

Ferryman reads only `Authorization: Bearer drk_…` as a key. It judges such a request by the key alone and ignores a session cookie. The request needs no `X-Requested-With` header, which every other state-changing request must carry. Any other `Authorization` header, such as one a login proxy adds, is ignored and the session decides. Keys start with `drk_`, so you can give a secret scanner that pattern.

The API describes itself at `/openapi.json`, with interactive documentation at `/docs` (through the web app, `/api/openapi.json` and `/api/docs`) and a reference to read at `/redoc`. All three are open without signing in, and they describe the API, not your deployment. The two pages load nothing from another site: Swagger UI and ReDoc ship in the API image. Its **Try it out** sends requests with your browser session, so it can read but can't change anything. A state-changing request needs the `X-Requested-With` header, which the documentation page doesn't send, and the page has no field to enter an API key.
