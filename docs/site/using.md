# Using Ferryman

This page covers each page of the web app, and the API keys that scripts use.

## Finding your way around

The sidebar lists Overview first, then the other pages in four groups: Data, Monitoring, Access and Settings. You see only the pages your role allows, and a group with no visible pages is hidden.

**Overview** summarizes recent activity: the rows moved, the recent runs, and any job that is failing or has a run waiting on someone. The switch above the list of recent runs sets how far back the Succeeded and Failed counts, the chart of runs and the list look: **1 h**, **4 h** (the default) or **24 h**. Each bar in the chart covers 5 minutes, 15 minutes or an hour, depending on the window. A bar counts the runs queued in that time, grouped by their current status.

The foot of the sidebar shows the organization, your email and the version the deployment runs. Quote the version when you report a problem.

Click your email to open the account menu, where you set the theme and the background, change your password and sign out. The theme is System (follow your device), Light or Dark. The background is what Ferryman draws behind its pages: Waves, Beams, Still or Bubbles. Ferryman saves both with your account, so they are the same in every browser you sign in from. The sign-in page always uses Still.

On a screen at least 1280 pixels wide, the round button on the sidebar's right edge folds the sidebar into a narrow column of icons, and unfolds it again. Ferryman remembers the fold in that browser only.

Every list has a round arrow at the end of its filters. It reloads the list with the same filters and page, without reloading the whole page.

![The sign-in page](./screenshots/sign-in.png)

## Connections

A connection is one database. It can be a **source** (Ferryman reads from it), a **destination** (Ferryman writes to it) or **both**. A connection that is both uses one set of settings and one password for the two roles.

**Both** is offered only for a connector that can read and write. MySQL / MariaDB and Azure Cosmos DB are sources only, and Snowflake is a destination only.

To add a connection, pick the role and the connector, fill in the settings, and use **Test** to check that it can connect. A connection that is both is tested in each role. Each connection needs a unique name, because the wizard and the pipeline pages tell connections apart by name.

You can change a connection's role later, but you can't take away a role that pipelines use.

**Passwords.** Ferryman stores passwords encrypted and never shows them again. If you change any other setting of a saved connection, you have to enter its password again. This stops anyone from pointing stored credentials at another server.

**Schema.** Leave a connection's schema empty to choose a schema for each pipeline in the wizard. Set it to make every pipeline on that connection use that schema. For a connection that is both, the schema applies to reading and to writing, so leave it empty if you want to read from one schema and write to another.

**Addresses Ferryman refuses.** Ferryman refuses to read from its own database server, whatever address or pooler the connection uses to reach it, and from a replica of that server. It also refuses to connect to link-local addresses and to the other addresses that cloud platforms keep for their own services (cloud metadata).

![The Connections page: each connection with its role, connector, server and schema](./screenshots/connections.png)

![Choosing a new connection's role (source, destination or both) and its connector](./screenshots/connection-new.png)

![The PostgreSQL connection form](./screenshots/connection-postgres.png)

### Changing where a connection points

A connection points somewhere else when you change its server, database, schema or container. Every pipeline that the change affects then restarts from the beginning, because what it has read so far came from the old location. Pipelines that read everything on every run (`FULL_LOAD`) carry on as before.

The change has these conditions:

- You need the permission to edit pipelines.
- You can't save the change while an affected pipeline has a run in progress, whatever that pipeline's read strategy. Wait for the run or cancel it, then save again.
- If an affected pipeline has a retry waiting out its backoff, Ferryman cancels the retry instead of refusing the save.
- Ferryman refuses the change if a pipeline would then write a table that another pipeline writes, or the table that it reads itself.

**Save changes** first works out which pipelines the change would restart. If there are any, a confirmation names them and says what changes for each. Ferryman saves nothing until you confirm.

After the save:

- You can't cancel the restart, because what the pipeline has read so far came from the old location.
- **Restart from…** offers no run from before the change.
- A `FULL_LOAD` pipeline that you later switch to `INCREMENTAL`, `CDC` or `CHANGE_TRACKING` starts from the beginning too.
- Ferryman drops a CDC pipeline's replication slot on the old server. If Ferryman can't reach the old server, the save tells you which slot to drop there by hand.

### Restricting access

**Access** limits who can use a connection's credentials. By default, everyone who may use connections can use every connection. Once you restrict a connection, only admins and the members of the [teams](#teams) you tick can:

- test it;
- browse its schemas and tables;
- edit or delete it;
- build a pipeline on it;
- change, run, pause, resume, disable, enable, restart or delete a pipeline on it, or cancel one of its runs.

A pipeline has two connections, and you need the use of both to act on it.

Everyone else still sees the connection in the list, marked **Restricted**, and sees its pipelines and their runs. For someone outside its teams, those pipelines are marked **Restricted** too and have no actions. In the wizard, the connection is shown but can't be picked.

The restriction applies to people and API keys, not to the scheduler, so a restricted pipeline keeps running on its schedule as before.

### Limiting runs at once

**Runs at once** limits how many runs use a connection at one time. Use it for a server that shouldn't carry the load of every worker at once.

- The limit counts the runs that a worker has started and that read or write through the connection. A pipeline that reads and writes through one connection counts once.
- Leave it empty for no limit. Every connection has no limit until you set one.
- The limit belongs to the connection, so two connections to one server each have their own.
- A run that the limit holds back stays queued and says what it is waiting on. In the meantime, the workers take the runs of other pipelines.
- Lowering the limit doesn't stop a run that is already going. The new limit applies from the next run that starts.

### The check before saving

When you create a connection or save an edit of one, Ferryman checks it first. A dialog shows whether it connects (as a source, as a destination, or as each) and what its credentials may do there: read the tables of its schema, and create tables in it.

- **A failed check** stops the save and says why. If a statement would grant the missing right, the dialog gives the statement. The form stays as you typed it.
- **A right that can't be checked** without changing the database is listed as not checked. You decide whether to save.
- **A right that only some pipelines need** is a warning. You decide whether to save.
- **When every check passes**, Ferryman saves the connection at once. The dialog stays open until you close it, and says above its checks that the connection was saved.

A check never creates a table, a schema or a row. If an edit would restart pipelines, the same dialog says which ones.

**Test** on the list runs the same checks on a saved connection. A connection that connects but lacks a right that every pipeline needs therefore fails the test. A right that only some pipelines need is a warning there too, and doesn't fail the test.

Only the web app runs this check before saving. The API still saves what it is sent ([API keys](#api-keys)), and offers the check as `POST /api/connections/check`.

### Pausing and disabling a connection

Anyone who may edit a connection can pause it, for example for a maintenance window, or disable it. In both states, no pipeline that reads or writes through the connection runs: no scheduled run, no retry and no run by hand.

- Runs that are already going finish.
- Runs that are already queued stay queued, and start when the connection is back.
- You can still create pipelines on a paused connection, and they wait with the rest. You can't create any on a disabled connection.

The pipelines keep their own status throughout. A pipeline that you had paused or disabled yourself stays that way when you resume or enable the connection. Pipelines that came due in the meantime are queued as soon as the connection is back, and start as its **Runs at once** allows.

A pipeline that the connection holds shows **Paused** or **Disabled** with the connection's name beside it. So does a [job](#jobs) with a step that uses the connection. A queued run that the connection holds shows the same in place of Queued.

## Pipelines

A pipeline copies one table from a source connection to a destination connection. The Pipelines page lists them, and each pipeline has a page of its own.

![The Pipelines page: each pipeline's route, schedule and last run, with its actions](./screenshots/pipelines.png)

You can filter the list by name, by source connection and by destination connection. Filtering by both connections gives the pipelines between that pair.

### Creating a pipeline

**New pipeline** opens a four-step wizard. The wizard keeps your choices if you reload or step away.

**1. Route.** Choose the source connection, schema and table, and where the data lands: the destination schema (which you can create from here) and table.

- Some tables are shown but can't be picked. These are source tables that already have a pipeline on that connection, and destination tables that another pipeline writes through any connection to that database.
- A pipeline can read and write one database, through a connection that is both or through two connections to it. It can't write the table it reads, so in that case the destination table name starts as `<schema>_<table>`.
- Ferryman compares names the way the database compares them. On SQL Server, `dbo.Orders` and `dbo.orders` are one table. On PostgreSQL, they are two.
- A Snowflake destination also asks how names are written, in upper snake case (`ORDER_ID`) or as in the source, and the default table name follows that choice ([Writing to Snowflake](./connectors.md#writing-to-snowflake)).

**2. Columns & key.** This step shows the table's columns, and you choose the key and the columns to copy.

- If the source table has its own primary key, the wizard picks it for you. If the table declares other unique keys, **Key to use** offers each of them.
- On a view, or on a table with no key, you tick the key columns yourself and accept that the database doesn't verify them. Someone whose role allows it can do the same in place of a table's own key ([keys and views](./connectors.md#keys-and-views)).
- Every column is copied unless you untick it (see [choosing the columns to copy](#choosing-the-columns-to-copy)).

**3. Behavior.** Choose the read strategy, the write mode, the delete handling, and what happens if a column's type changes (see [when the source's columns change](./connectors.md#when-source-columns-change)).

- For `INCREMENTAL`, you also choose the cursor column and the rows per run (see [backfilling in parts](#backfilling-a-large-table-in-parts)).
- The wizard offers only valid combinations.
- The wizard names each choice in words (**Full load**, **Soft delete**). This guide uses the names that a [pipeline file](./files.md) and the API take (`FULL_LOAD`, `SOFT_DELETE`).
- The **lineage columns** come last, and each is off unless you turn it on. **Run that wrote each row** adds `_run_id`, and **When each row first arrived** adds `_first_seen_at` (see [what the options mean](./connectors.md#what-the-options-mean)).

**4. Schedule & review.** Choose the schedule ([every N, a freshness target, set times of day or by hand](./index.md#how-it-works)), a time limit for each run and how a failed run is retried. The step ends with a summary.

| Setting | Unless you set it | What you can set |
|---|---|---|
| Time limit for each run | 24 hours | |
| Retries of a failed run | 3 | From no retries to 10 |
| Wait before the first retry | 1 minute | Up to an hour |
| Wait before each later retry | Twice the wait before it | No wait is over 24 hours |

A pre-flight check connects to the source and runs the checks that the first run would. You can't create the pipeline until the check has finished, or has reported that it couldn't run.

Sometimes the destination would hold less than the source in a copied column, such as SQL Server's seventh fractional digit in PostgreSQL, or a `numeric` with no declared scale in SQL Server. The check then lists the column, and Ferryman creates the pipeline only once you accept the loss ([when the destination holds less than the source](./connectors.md#when-the-destination-holds-less-than-the-source)).

![Wizard step 1, Route: source connection and table, destination connection and table](./screenshots/wizard-route.png)

![Wizard step 2, Columns & key: the table's columns, with its primary key picked](./screenshots/wizard-key.png)

![Wizard step 3, Behavior: read strategy, write mode and delete handling](./screenshots/wizard-behavior.png)

![Wizard step 4, Schedule & review: the schedule, the summary and a passed pre-flight check](./screenshots/wizard-schedule.png)

### Pipelines for several tables at once

Above the wizard, **Several tables** creates a pipeline for each of the tables you tick, in one pass. Use it when the tables of a schema can share one setup.

1. **Route:** Choose one source connection and schema, the tables you tick, and one destination connection and schema. A name filter narrows the list, and **Select all shown** ticks the tables that the filter leaves. Tables that already have a pipeline are shown but can't be ticked. You can tick up to 200 tables in a pass.
2. **Behavior** and **Schedule:** You choose these once, for every table. For `INCREMENTAL`, the cursor is one column name for all the tables. The list shows how many of the ticked tables have each column.
3. **Review & create:** The step lists every ticked table, the pipeline it gets and where it writes. Each table is checked against the source the way a single pipeline is.

The tables share the source, the destination, the behavior and the schedule. Each table keeps its own primary key, its own destination table (named the way the single-pipeline wizard names it) and its own pipeline, named `<schema.table> → <destination connection>`. You can't change columns, keys or names here. Edit a pipeline afterwards, or create it on its own.

A table that can't take the shared setup is **left out**, with the reason beside it. Ferryman never gives it a different setup. A table is left out when:

- it has no primary key at the source, which is the case for every view (create its pipeline on its own, where you can pick and accept a key);
- it doesn't have the cursor column;
- its destination table or pipeline name is already taken;
- the pre-flight check refuses it.

For a schema whose tables need different setups, make two passes. The tables done in the first pass can't be ticked in the second.

Ferryman creates each pipeline separately, so one that fails doesn't stop the others. **Retry failed** tries only the failed ones again.

When each pipeline's first run is queued depends on the schedule:

- With a Fixed interval or Freshness SLA schedule, the first run is queued as soon as the pipeline is created.
- With At set times, the first run is queued at the first set time.

These runs start as workers are free, ahead of runs queued after them. To keep them from all loading one server at once, set **Runs at once** on its connection first. The review then says the most runs that go at one time.

Two kinds of source can't be set up this way, so you create one pipeline at a time for them: a source whose streams are folders (Blob Storage), and a source that has read settings of its own (Cosmos DB).

### A pipeline's page

A pipeline's page shows:

- where it reads and writes;
- its settings;
- row totals;
- when it runs next;
- the destination columns no longer in the source;
- the data loss accepted, and any loss that a run found and nobody has accepted;
- its run history, charts of its last 30 successful runs, or its schema history. The switch at the right of the card chooses between **Runs**, **Charts** and **Schema**.

![A pipeline's page: its route and settings, row totals, next run and its run history](./screenshots/pipeline-detail.png)

**The schema history** lists what runs changed in the destination table ([when the source's columns change](./connectors.md#when-source-columns-change)), newest first. It has a row for each run that changed something, with every change the run made, back to when the pipeline was created.

- **View run** opens that run in the run history.
- A change stays in the schema history after [run retention](./operations.md) has deleted its run. The row then says that the run is no longer kept.
- In the run history, a run that changed the table is marked **Schema changed**, and its opened row lists the changes.

![A pipeline's schema history: the runs that changed the destination table and what each changed, down to when the pipeline was created](./screenshots/pipeline-schema.png)

**The charts** cover three things.

**Throughput** is the rows each run moved per second. Ferryman divides the rows the run read by the time it worked, from when a worker started it to when it finished. The wait for a worker is left out.

- **Trend** is the median of the 20 rated runs before each run. It shows once five runs have been rated.
- A run under 60% of its trend is marked as an **Anomaly**.
- A run that worked for less than five seconds is not rated, because it is mostly connecting and preparing, however many rows it read. A run that read no rows is not rated either.
- Ferryman finds the rated runs for a trend however far back they are, so a pipeline whose runs mostly read nothing still shows a trend.

**Timing** is where each run's time went:

- **Queued** is waiting for a worker, from when the run was due.
- **Read** is getting rows from the source.
- **Staging** is writing them to the destination's staging.
- **Merge** is the merge into the destination table.

Connecting and preparing the destination's table are in none of the four. The bar across the top of the charts, **Average share of a run's time**, is each stage's share over those runs. Snowflake uploads staged rows as files and loads them into its table as the merge begins, so that load shows under Merge.

**Rows per run** is the rows each run read, inserted, updated and deleted.

![A pipeline's charts: Throughput with its trend, Timing with each stage's share, and Rows per run](./screenshots/pipeline-charts.png)

When the latest rated run is an anomaly, the page says so above the pipeline's settings. It says how far under the trend the run was, and which stage most of the extra time went to. Ferryman compares a pipeline only with its own earlier runs, so the trend of a table that grows slowly moves with the table.

### A pipeline's actions

| Action | What it does |
|---|---|
| Run now | Queues a run at once, whatever the schedule. |
| Pause / Resume | Stops or restarts the schedule. |
| Disable / Enable | A hard stop: no schedule and no manual runs. |
| Restart from… | Makes the next run read from the beginning, or from a past watermark. For `INCREMENTAL`, `CDC` and `CHANGE_TRACKING` only. |
| Edit | Changes the pipeline's settings, but not its source table or destination. |
| Delete | Removes the pipeline and its history, and optionally drops the destination table too. |

**Run now.** If a retry is waiting out its backoff, Ferryman cancels it in favor of this run.

**Pause / Resume.** Pausing also cancels what the schedule had queued and no worker has started: a retry waiting out its backoff, or the next part of a capped read. You can still run a paused pipeline by hand, unless [a job run is holding its step](#jobs) for it.

**Disable / Enable.** If a run is already queued when you disable the pipeline, Ferryman cancels the run when a worker picks it up.

**Delete.** If Ferryman couldn't clean something up (the pipeline's CDC replication slot, its staging table), a message names it and stays until you close it. If you chose to drop the destination table and the delete then could not finish, the pipeline stays, and its next run reads from the beginning, because its table may be gone. You can't cancel that restart.

#### Restart from…

After a restart, the next run reads from the beginning. A `CDC` or `CHANGE_TRACKING` pipeline takes a new snapshot.

For `INCREMENTAL`, the next run can instead read from the watermark that a past successful run left, rather than from where the last run stopped. The dialog lists the latest 20 watermarks, each once and as stored.

- You can optionally have the pipeline run at once.
- The restart shows on the page until a run succeeds, and you can cancel it until then, unless Ferryman set it.
- Rows already in the destination are matched on the primary key, so nothing is duplicated. Nothing is emptied first.
- You can't restart while a run is in progress. If a retry is waiting out its backoff, Ferryman cancels the retry instead of refusing the restart.

#### Edit

**Edit** changes:

- the name and description;
- the behavior: read strategy, write mode, delete handling, what happens if a column's type changes, and the lineage columns;
- the key, the cursor, the columns copied and the rows per run;
- the schedule, the time limit and the retries;
- a SQL Server destination's [lock](./connectors.md#writing-to-sql-server).

You can't change the source table or the destination.

Some changes wait on the pipeline's runs:

- You can't change the behavior, the key, the cursor or the columns copied while a run is in progress. If a retry is waiting out its backoff, Ferryman cancels the retry instead of refusing the edit.
- You can't change the read strategy or the cursor column while a restart from a past watermark is pending.

Changing the read strategy, the key or the cursor needs the table's columns. Those three settings stay as saved until the columns have loaded, and if the columns couldn't be loaded. They also stay as saved for a role without "Browse tables and schemas through a connection's credentials, and create schemas". Everything else can still change.

`CDC` is offered only for a table that has a change feed, which for Blob Storage means a Delta table.

An edit affects retries in two ways. A retry that is already queued keeps the wait it was given. If the latest run failed for good and you raise the retries, Ferryman retries that run.

### Choosing the columns to copy

A pipeline copies every column unless you choose otherwise. On the **Columns & key** step, and when you edit a pipeline, each column has a **Copy** box.

**What is copied**

- The primary key is always copied, because writes are matched on it. For `INCREMENTAL`, the cursor column is always copied too, because the cursor is how a run knows where it got to.
- While every box is ticked, the pipeline copies every column, including any that the source table adds later.
- Once you untick a box, the pipeline copies only the ticked columns. A column that the source adds later isn't copied until you tick it in the pipeline's edit form, which shows it unticked.
- JSON that is read whole, as one `payload` column, has no **Copy** boxes. Every column is copied.

**How columns are left out**

- For a PostgreSQL source, table reads select only the copied columns. Other sources, and CDC changes, carry whole rows, and Ferryman drops the other columns before it stages the rows.
- Ferryman doesn't create a left-out column in the destination. If the destination table already has the column, the column stays, and the rows already there keep their values in it.
- From then on, updated rows leave that column as it is, new rows have no value in it, and a `REPLACE` empties it.

**Ticking a column that was left out**

- Ferryman copies the column from the next run, into the rows that each run writes.
- Under `MERGE`, the edit form offers to restart from the beginning after saving, so that the rows already copied get the column too.
- A `FULL_LOAD` pipeline reads every row on each run, so it doesn't need a restart.
- `APPEND` never rewrites a row it already has, so those rows stay without the column.
- If the source has the column as NOT NULL, the destination column stays nullable while rows without a value remain. It becomes NOT NULL on the first run after they are filled.

### Backfilling a large table in parts

An `INCREMENTAL` pipeline reads everything past its watermark in one run, so its first run reads the whole table. On a large table, a dropped connection late in that run means starting again. **Rows per run** caps each run, so that a failure costs one part and not the whole read.

- A run stops after that many rows, merges them into the destination table and succeeds like any other run.
- The next run is queued at once, whatever the schedule (even for a `MANUAL` pipeline), and starts where the last one stopped.
- A failed run is retried from the last part that succeeded, so a lost connection costs one part.
- The pipeline's page says **Backfilling** with the rows read so far, and its next run is **Next part of the backfill**.
- A run that reads fewer rows than the cap ends the backfill, and the schedule takes over again.
- Every run is capped, not only the first. If the pipeline catches up after a long pause, it reads in parts too.
- To stop between parts, pause the pipeline. When you resume it, the next part starts at once. Each part's rows are in the destination as soon as the part succeeds, so the table fills while the backfill runs.
- No rows are skipped if you clear **Rows per run** or change the key during a backfill, or use **Restart from…** on one of its parts. The next run reads again from the cursor value that the part stopped at.

Two other kinds of read can be capped, and they work the same way: the next run is queued at once, and the page says **Backfilling**.

- A folder of files (Blob Storage, S3) can be capped by files, with **Files per run** among its file settings ([connectors](./connectors.md)).
- A Cosmos DB container's `CDC` read can be capped by documents, with **Documents per run**.

A capped read goes in cursor order, then primary key order. Add an index on the cursor column and then the key (`(updated_at, id)`). Without it, each part sorts the rest of the table. See [known limits](./limits.md).

## Jobs

A **job** runs several steps in a set order, on one schedule. A typical job loads some tables, then others, then rebuilds what is made from them.

Each step starts when the step before it has succeeded, or together with that step if you set it to run beside it. If a step fails or is canceled, the job stops there and the later steps don't run.

A step is one of two things:

- **A pipeline.** The job starts a run of the pipeline and waits for the run to end. The pipeline keeps its own retries, so the step fails only when the pipeline has no retries left, or stops on a configuration error.
- **SQL**, run on a destination connection: PostgreSQL, SQL Server or Snowflake. Use it for what comes after a load, such as rebuilding a summary table from the tables that the earlier steps wrote.

### Creating a job

Under **Jobs**, **New job** takes a name, the steps and a schedule. A job holds up to 50 steps.

**Pipelines as steps**

- A pipeline can be a step when its schedule is **Manual** and it is in no other job, because the job is what starts it.
- While a pipeline is a step, you can't give it a schedule of its own or delete it. Take it out of the job first.
- **Run now** on the pipeline still works, except while a job run is at the pipeline's step and has still to run it. That is the case when a run of the pipeline is queued, when a retry is waiting, or when the pipeline is paused and the job run is holding the step for it. To run the pipeline by hand then, resume the pipeline or cancel the job run.
- A pipeline with a row cap (**Rows per run**) is read to the end as one step. The job runs it part after part, and starts the next step only when a run has read everything.

**Steps side by side**

- Every step after the first has a switch, **Run beside step N**. The switch starts the step together with the step above it instead of after it.
- Steps joined this way run side by side. For example, a job can load five tables at once, then rebuild what is made from them.
- The step after them starts when every one of them has succeeded.
- If one of them fails or is canceled, the others still finish what they are doing, and then the job stops. The job run is failed if any of them failed, and canceled otherwise.

**Schedule and runs**

- A job's schedule is a fixed interval, set times of day, or manual. It can't be SLA-driven.
- A job runs one run at a time. If a scheduled time comes while a run is still going, the job runs once for it, as soon as that run ends.
- An edit changes the job's next run. A run under way keeps the steps it started with, and the history shows what each run ran.

### A job's page

A job's page draws its steps as a flow, left to right, in the same cards and lines as Data flow. Each step has a column, steps that run side by side are stacked in one column, and a line runs from each step to every step that waits for it.

Above the flow, the page says:

- how the last run went;
- its schedule;
- when the next run is;
- how long a run usually takes (the median of its latest successful runs);
- how its latest runs ended.

**Steps** switches the flow for the same steps as a numbered list, with each SQL step's text, its connection and its retries. **Diagram** goes back. The choice is kept in the page's address, so a link keeps it.

Below the flow are the job's parameters, if it has any, and its runs.

Pausing a job stops its schedule. A run under way carries on, and **Run now** still works.

### A job run

Each run has a page of its own, opened from the job's list of runs. The page shows the same flow, with each step's status, its rows and how long it took. The lines into a step that is running now move, and the lines into a step that the run has not reached are dotted.

Under the flow, the page lists each step's attempts: when each attempt started, how long it took, the rows it read and wrote or the rows its SQL affected, and the error of a failed attempt.

- A pipeline step links to its runs on the Runs page.
- A SQL step's error is the database's own words, which can quote a row. So the error is shown only to someone who may use the step's connection.

A run can be canceled, retried, or started part way through:

- **Cancel run** cancels the step that the run is on and every step running beside it. No later step starts.
- **Retry from failed step** is offered on a run that failed or was canceled. It starts a new run of the job as the job is now, beginning at the step where the old run stopped.
- **Run from step**, on the job's page, starts a run at the step you choose and leaves out the steps before it. Steps that run side by side start together, so the run starts at the first of them.

**Retry from failed step** has these rules:

- It leaves out the steps before the step where the old run stopped. It also leaves out that step and the steps beside it if they had already finished.
- Fix what failed first. An edited SQL step runs with its new text.
- Only the job's latest run can be retried, and only while the job still has the same steps in the same order.
- A SQL step is identified by its name, so a job with two SQL steps of one name can't be retried this way.
- When a retry isn't possible, use **Run from step**.

A step shows one of three labels when it doesn't run:

| Label | Meaning |
|---|---|
| **Left out** | The run leaves the step out. |
| **Not started** | The run has not reached the step yet. |
| **Not run** | The run ended without starting the step. |

### When a step has to wait

A step waits when its pipeline is paused, or when a connection it uses is paused or disabled. A step that is waiting this way says what it waits on, and the run shows as **Waiting**.

- A run that has waited longer than an hour (`FERRYMAN_JOB_WAITING_ALERT_SECONDS`) sends an alert, once.
- A scheduled job starts no new run while one waits.

**A paused pipeline** holds its step. The run waits there until the pipeline is resumed, then carries on. Steps beside it still run, and no later step starts.

- This holds whether the pipeline was paused before its step came, while its run was queued and no worker had started it, or while a retry of it was waiting. That run starts after the resume.
- If a step beside it fails or is canceled, the job stops without waiting for the resume. The held step then shows as **Not run** if it had not started, and as **Canceled** if the pause had canceled a queued run or retry of it.

**A disabled pipeline** fails the job run when its step comes.

**A paused or disabled connection** holds every job with a step that uses it. A step uses a connection if it is a pipeline step that reads or writes through it, or a SQL step that runs on it.

- The job starts no run, on its schedule or by hand, until the connection is back.
- The job's page and the Jobs list show **Paused** or **Disabled** with the connection's name. **Run now**, **Run from step** and a retry say why they can't start.
- The job keeps its own status, so a job that you paused yourself stays paused.
- A scheduled job that came due in the meantime runs once when the connection is back.
- A run that is already going when the connection is paused or disabled carries on, and waits at the step that uses the connection until the connection is back. If a step beside that one fails or is canceled, the job stops without waiting.

**A change while a step waits for a retry.** If you edit a pipeline, restart it or change where its connection points while its step waits for a retry, the job run does not end. The attempt is queued again at once.

### SQL steps

A SQL step sends its text to the database as written, apart from the [parameters](#parameters) it names. It runs with the connection's own sign-in, so it may do whatever that sign-in may do. Treat the permission to write a SQL step as the permission to run anything on those databases.

**Who may write one.** Adding a SQL step, or changing its SQL or its connection, needs the permission `jobs:sql` and the use of the connection. Among the built-in roles, only Admin has it, and an API key can't be given it.

- Without `jobs:sql`, you can still reorder, remove and run SQL steps that exist, and lower their retries.
- Raising a step's retries needs `jobs:sql`, because it runs someone else's SQL more often than its author allowed.

**Who can read it.** Anyone who may view jobs can read a step's SQL. The audit log keeps the text each time a job is created or changed.

**One transaction, where the database has one.** PostgreSQL and SQL Server run the whole text in one transaction, committed at the end, so a failure part way leaves nothing behind. Snowflake commits each DDL statement (`CREATE`, `ALTER`, `DROP`) by itself, whatever transaction it is in.

**A name without its schema.** Where the database looks for such a name depends on the database, so write the schema when it matters.

- On Snowflake, the name is in the connection's schema (`PUBLIC` when the connection names none). If that schema doesn't exist yet, the step has no schema to fall back on, and its SQL must name one or create it.
- On PostgreSQL and SQL Server, the name is wherever the sign-in's own default puts it (`public` and `dbo` unless the database says otherwise), whatever schema the connection names.

**Retries are off unless you turn them on.** Nothing dedups what free SQL writes, so Ferryman runs a failed SQL step again only if you give the step retries. Give it retries when running the SQL twice is safe. Ferryman never retries an error that the same SQL would meet again: its syntax, a missing table, a refused permission or a broken constraint.

**Time limit.** Ferryman stops a SQL step at `FERRYMAN_RUN_TIMEOUT_SECONDS`, as it stops a run, and cancels its statement.

**Not on Ferryman's own database server.** Ferryman refuses a SQL step on the server that holds Ferryman's tables.

**Deleting the connection.** A connection with SQL steps can't be deleted, or stop being a destination, until the steps are gone.

### Parameters

::: v-pre

A SQL step's text can name a value in double braces, and the run fills it in:

```sql
DELETE FROM marts.sales_summary WHERE day = {{ params.day }};

INSERT INTO marts.load_log (job_run, rows_loaded, loaded_until)
VALUES ({{ run.id }}, {{ steps["daily_sales"].rows_written }}, {{ steps["daily_sales"].watermark_after }});
```

A value never becomes part of the text. Ferryman hands the value to the database separately from your SQL, held on the session, and puts in its place an expression that reads it, typed.

So a parameter is only ever a value. It can't be the name of a table or a column, or a piece of SQL. Nothing that a value holds, a quote included, changes what the statement does.

Write a parameter bare, never inside quotes. Inside a string, it is not replaced by its value.

#### The three kinds of parameter

**The run's own.** Both times are a date and time.

| Parameter | Value |
|---|---|
| `{{ run.id }}` | The run's id, as text. |
| `{{ run.scheduled_for }}` | The time the schedule set for the run. NULL for a run started by hand. |
| `{{ run.started_at }}` | When the run was queued. |

**The job's parameters:** `{{ params.name }}`. You define them on the job's form under **Parameters**, each with a name, a type and a default. A job holds up to 20.

**What an earlier step produced:** `{{ steps["Step name"].value }}`. The step is identified by its name: a pipeline's name, or the name you gave a SQL step.

- The step must have finished before yours starts. It must be a step above yours, never one that yours runs beside.
- Two steps with one name can't be told apart, so neither can be named. A step whose name has a `"` or `}}` in it can't be named either. Rename the step first.
- A SQL step has `rows_affected`, `started_at` and `completed_at`.
- A pipeline step has the values in this table.

| Value of a pipeline step | Type | What it is |
|---|---|---|
| `rows_read`, `rows_written`, `rows_inserted`, `rows_updated`, `rows_deleted` | Whole number | The run's counts. A count that the destination didn't report is NULL. |
| `started_at`, `completed_at` | Date and time | When the step started and ended. |
| `watermark_before`, `watermark_after` | Text | Where an `INCREMENTAL` read began and ended. NULL for a pipeline that has no watermark. |

A watermark is text whatever its column's type, so cast it in your SQL. When a step took several runs, as a pipeline with **Rows per run** does, the counts are the sum of those runs, and the times and watermarks span them all.

#### Parameter types

| Type | Written as | PostgreSQL | SQL Server | Snowflake |
| --- | --- | --- | --- | --- |
| Text | anything | `text` | `nvarchar(4000)` | `VARCHAR` |
| Whole number | `30` | `bigint` | `bigint` | `BIGINT` |
| Number | `0.25` | `numeric` | `decimal(38, 10)` | `NUMBER(38, 10)` |
| Date | `2026-01-31` | `date` | `date` | `DATE` |
| Date and time | `2026-01-31T08:00:00Z` | `timestamptz` | `datetimeoffset` | `TIMESTAMP_TZ` |
| True or false | `true`, `false` | `boolean` | `bit` | `BOOLEAN` |

A date and time must say its zone and is kept in UTC. A number holds up to 28 digits before the decimal point and 10 after. An empty default is NULL.

#### Working with parameters

**What a step can use is listed on the form.** Under a SQL step's text, **Available parameters** opens every value that the step can use, each written as you would type it.

**Checked when the job is saved.** Ferryman refuses a name that isn't there, and names the step and the name. That covers a parameter the job doesn't define, a step the job doesn't have, and a value that the step doesn't produce. Only braces that begin with `run`, `params` or `steps` are read as a parameter. Any other braces in your SQL are sent as they are.

**A value for one run.** **Run now** and **Run from step** ask for the job's parameters, each starting at its default. The API's `POST /jobs/{id}/runs` takes them as `parameters`. A scheduled run has the defaults. Ferryman refuses a value that doesn't fit its type before the run starts.

**Who may do what.** Defining a job's parameters, or changing a parameter's name, type or default, needs `jobs:sql`, as writing the SQL does. Giving a run other values needs only `jobs:operate`. Whoever may run the job chooses which rows its SQL acts on, never what the SQL is. If that is too much for a parameter, write the value into the SQL instead.

**Where values show.** A job run's page lists the values the run was queued with, and each SQL step's attempt lists the values it ran with. Anyone who may view jobs can see them, so don't put a secret in one. The audit log keeps a job's parameter definitions. For a run, it keeps only which parameters were given a value, never the values.

**A retry keeps the run's values.** **Retry from failed step** runs with the values that the failed run had, and with what the left-out steps produced in that run. **Run from step** is refused when a step it would run names a value of a step it would leave out.

**A renamed step.** A step is identified by its name, so put the new name in the SQL when a name changes.

- Renaming a SQL step that another step names is refused at the save.
- Renaming a pipeline is not checked against jobs. **Run now** is then refused with the reason, and a scheduled run stops at the SQL step with a config error.

**SQL that builds SQL.** A value is safe as a value. If your own SQL builds a statement from it (`EXECUTE format(...)`, `sp_executesql`, `EXECUTE IMMEDIATE`), guarding what that statement does with the value is up to you.

:::

See [known limits](./limits.md) for what a SQL step can't do.

## Catalog

**Catalog** shows the tables your pipelines write, and what each table holds now. It shows metadata only, never a row.

**Who sees it.** Anyone who may both use connections and view pipelines. A restricted connection that you can't use is still listed, marked **Restricted**, with the names of the tables its pipelines write. Ferryman doesn't read those tables from the destination for you, so you see no columns, rows or size.

**The tree** lists each kind of database that has a destination connection (PostgreSQL, SQL Server, Snowflake, Azure Blob Storage). Under each kind are its connections, then the schemas or containers, then the tables that its pipelines write.

The list of tables comes from Ferryman's own records, not from the destination. A table that no pipeline writes isn't shown, such as another team's table, or a table that was kept when its pipeline was deleted.

**The details** beside the tree show the level you choose, with the levels above it as links back up (**warehouse / dst / orders**).

| Level | What the details show |
|---|---|
| A connection | Its server, and the tables its pipelines write, each with its pipeline. |
| A schema | Its tables. |
| A table | Its figures across the top, then its columns (type, whether nulls are allowed, its primary key), its estimated rows and size, the pipeline writing it and how that pipeline's last run went. At the foot is where that pipeline reads. |

A table is read from the destination only when you open it. A table whose pipeline hasn't run yet is **Not made yet**.

Each column type is shown by the name its database uses:

- PostgreSQL's short names (`varchar(20)`, `timestamptz`);
- SQL Server's names as declared (`nvarchar(10)`, `numeric(10,2)`);
- a Delta table's own names (`long`, `array<integer>`).

**Schema changes**, under a table's columns, lists the latest 10 changes that its pipeline's runs made to the table, newest first, as the pipeline's [schema history](#pipelines) does. **View run** opens that run on the pipeline's page, and a longer history links to the whole history there. Only someone who may view runs sees this list.

**Row counts and sizes** are the database's own estimates (PostgreSQL's statistics, SQL Server's partition counts), not a count of the table.

- A table that was never analyzed has no estimate.
- SQL Server shows no size, because that needs a permission that a destination's login seldom has.
- A Delta table shows neither rows nor size.

**Refresh** on a table reads its rows, size and columns again, so you can see a run's changes without reloading the page. On a destination or schema, it reads again which tables its pipelines write. **Table name contains** narrows the tables.

![The Catalog: a destination's schemas and tables, one table's columns, its schema changes and the pipeline writing it](./screenshots/catalog.png)

## Data flow

**Data flow**, under Monitoring, is a lineage diagram of where data moves: from the tables that pipelines read, through the pipelines, to the tables they write. Anyone who may view pipelines can see it.

![Data flow: a connection's tables, the pipelines between them, their status and the rows they moved](./screenshots/data-flow.png)

**The figures above the diagram** count what it shows: the pipelines in the window, the rows they read, how many are failing (and which), and the connections they read from and write to.

**Rows** are those read by successful runs in the window. The window is **24 hours**, **7 days** or **30 days**, chosen above the diagram. A failed run's rows aren't counted, because its retry reads them again. A full load reads its whole table on every run, so its count stays high when nothing changed.

### The two levels of the diagram

**First, connections.** Every connection that pipelines read from is on the left, joined by a line to every connection they write to, on the right.

- Each card says how many pipelines use the connection, how many of them are failing, and the rows they read.
- A connection that is both a source and a destination has a card on each side.
- Choose a connection to see its tables and the pipelines between them. **All connections** goes back.

**Then, tables and pipelines.** This level shows the tables that the connection's pipelines read, the pipelines, and the tables they write.

- A pipeline's card gives its status in words (Succeeded, Failed, Config error, Queued, Running, Canceled, Paused, Disabled, No runs yet) and its rows and runs.
- The pipeline's name opens the pipeline.
- A pipeline that is a job's step names its job, because the job is what runs it. A job's SQL steps are not drawn.

### Reading the diagram

Beside each status is a dot in the status's color:

| Color | Status |
|---|---|
| Green | Succeeded |
| Red | Failed or config error |
| Amber | Paused |
| Blue | Queued or running |
| Gray | Disabled, canceled or no runs yet |

- A failing pipeline's card is outlined in red and its lines are dashed red.
- A pipeline that is running now is outlined in blue, and the dashes of its lines move toward where the data goes.
- Every line ends in an arrowhead at the card that the data goes to.
- A name too long for its card is cut. To read it whole, point at it or move to it with the keyboard.
- To follow a path, point at a card or focus it. The card and everything upstream and downstream of it light up, the other cards go flat and the other lines fade.

### The table view and the run history

**Table** lists every pipeline shown, with where it reads and writes, its status, its job if it is a step of one, its successful runs and its rows. **Diagram** goes back. The choice is kept in the page's address, so a link keeps it. On a phone, the table shows instead of the diagram. The round arrow reloads the flow.

A line under the diagram (or the table) says when the kept run history starts. It appears when [run retention](./operations.md) has removed runs inside the window, or when the deployment is younger than the window. Retention keeps each pipeline's latest run whatever its age, and those runs are counted. Rows that other runs moved before that date may be missing.

## Runs

**Runs** lists every run, newest first. A pipeline's own list of runs has the same filters.

| Filter | What it keeps |
|---|---|
| Pipeline | The runs of one pipeline. |
| Status | The runs with that status. Running is a run under way at any stage, a queued one included. Failed is a run that stopped on an error of either kind. |
| **From** and **To** | The runs queued on those days, both days included, by your browser's clock. Either can be left empty, and the x beside a chosen day clears it. |

The filters and the page number are in the page's address. You can therefore bookmark a filtered view or send it to someone, and Back returns to it.

Each run shows what it is doing or what happened to it:

- A run in progress shows its stage and a live count of rows read.
- A run that a job started names the job in the **Job** column, and its details say so too. Both link to the job run. A job run's page links back here, to the steps of that run alone.
- A failed run leads with its error and says whether another attempt is coming. The full traceback is one click away.
- A queued run that a connection's **Runs at once** holds back says so. It names the connection only if you may view pipelines.
- A run's details list what the run changed in the destination table: columns added, widened, converted or kept, and columns no longer in the source.

You can cancel a run while it is queued or running. Ferryman interrupts the database call that the run is in within a heartbeat (`FERRYMAN_WORKER_HEARTBEAT_SECONDS`). On PostgreSQL and SQL Server, that rolls back a merge under way. A Delta table's commit that is already under way still completes.

A `CONFIG_ERROR` means that the pipeline or a connection needs fixing. Ferryman never retries it.

![The Runs page, with a failed run opened to show its error](./screenshots/runs.png)

## Alerts

Alerts tell you when a pipeline, a job or an API key needs attention. Under **Alerts**, an admin adds webhook channels, and every enabled channel gets every alert.

### What sends an alert

- A pipeline whose run **failed for good**. That is a configuration error, a failure with no retry left, or any failure on a paused or disabled pipeline.
- That pipeline **recovering**, at its next successful run.
- A **job** whose run failed, and the job recovering at its next successful run. A pipeline that fails as a job's step sends no alert of its own, because the job's alert names the step.
- A **job run** that has waited more than an hour on something only a person can end: a paused pipeline, or a paused or disabled connection.
- An `SLA_DRIVEN` pipeline whose data is older than its SLA (plus a grace of 5%, at least a minute), and its data being fresh again.
- An **API key** two weeks from expiring.

For the SLA alert, the age of the data counts from the pipeline's last successful run. If the pipeline was resumed, enabled or switched to `SLA_DRIVEN` after that run, the age counts from that later moment. So a pipeline that comes back from a long pause gets a full SLA period before it counts as late.

A pipeline that keeps failing sends one alert, and no more until it recovers.

An alert carries only the last line of the error. It leaves out the traceback, which can hold row values. When `FERRYMAN_PUBLIC_URL` is set, the alert links to the pipeline or to the job run.

### Channels

There are two formats:

- **Slack** posts `{"text": …}`, which Slack and Mattermost incoming webhooks accept.
- **JSON** posts the whole event, for a receiver of your own. Microsoft Teams workflows need one.

A channel's URL must be `https://`. It may not resolve to a link-local address or to Ferryman's own database server. Ferryman checks this again before every send, and sends to the address it checked. It doesn't follow redirects.

A channel's **Send a test alert** button posts one at once. The button is disabled while the channel is turned off, and the API refuses a test alert then too.

### How alerts are sent

The scheduler sends alerts in order for each pipeline, so a recovery waits behind its failure.

- It retries a timeout, HTTP 408, 429 or 5xx with backoff for about an hour.
- It gives up at once on any other answer.
- A `Retry-After` on a 429 or 503 holds back every alert queued for that channel without spending their attempts.

The page lists every attempt.

![The Alerts page: a Slack webhook channel](./screenshots/alerts.png)

## Processes

**Processes**, under Monitoring, lists each scheduler and worker that the deployment is running. Use it to see that Ferryman itself is alive and keeping up, without opening another tool. It needs the permission `processes:view`, which Admin has and which a custom role or an API key can be given.

![The Processes page: a scheduler and a worker, both responding, under the queue wait of the last day](./screenshots/processes.png)

Each process reports itself to the database every few seconds, and the page reads those reports. The page asks again every five seconds while it is open, and asks for the queue wait once a minute.

### The list of processes

A row shows:

- the process's name. A worker's name is its `FERRYMAN_WORKER_ID`, and a scheduler's is its host name;
- a badge before the name: a green up arrow while the process is running, and a red down arrow once it is not responding;
- when the process was last seen;
- how long it has been running;
- its version.

**Memory and CPU** are each process's own, as of its last heartbeat. Memory is what the process holds. CPU is what it used since the heartbeat before, as a share of one core, so a process busy on several threads can show more than 100%. They are not the container's figures: the page doesn't know the pod's limit, and shows no history.

**A scheduler's row** says when its last tick finished and how long the tick took, and counts the ticks that have failed since the scheduler started. With several schedulers, each has a row of its own.

**A worker's row** names the run or the job's SQL step that the worker holds, with its status and when it started, or says that the worker is idle. Each run is shown on the worker that claimed it, even when two workers were started with the same `FERRYMAN_WORKER_ID`.

### When a process is not responding

**Not responding** means that the process has missed three heartbeats in a row (90 seconds with the default `FERRYMAN_WORKER_HEARTBEAT_SECONDS`), or has been silent for `FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS` if that is sooner.

- A worker that went silent still holds its run until the scheduler takes the run back, after `FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS`. Its row says so.
- A process that stops cleanly leaves the list at once. A process that went silent stays for a day.
- A process that can't write its report to the database shows as not responding, although it may still be working.

When no scheduler responds, the page says so above everything else. With no scheduler running, nothing is scheduled or retried, and no alert is sent until one is back. The page says the same when no worker responds.

### The figures and the queue wait

**The figures above the list** count:

- the schedulers and workers that respond;
- the runs and SQL steps waiting for a worker, with how long the oldest has waited;
- the alerts not yet sent.

A run that is waiting out a retry's delay, or that a connection's limit or pause holds back, is not waiting for a worker and is not counted.

**Queue wait** charts how long pipeline runs waited for a worker in each of the last 24 hours, by the hour in which a worker took them. It shows the typical wait (the median) and the longest wait. A wait that keeps growing means that the workers are not keeping up, and more workers would help.

- The wait is counted from when a run was due, so a retry's delay is not in it.
- Time that a connection's pause or limit held a run back is in it, because a finished run no longer says what it waited on.
- SQL steps are not counted.

### What the page can't tell you

- **That the API or the database is down.** The page is read from the database through the API, so in that case it just fails to load.
- **Memory and CPU against the container's limit, or over time.** The page shows each process's memory and CPU now. Only the queue wait has a history.
- **CPU throttling, restarts or OOM kills.** Only the platform that runs the containers can see those.
- **That a process died.** Nothing on this page sends an alert when a process dies. Keep the platform's own monitoring, or the [Prometheus alerts](./deployment#metrics), for that.

## Organization

A deployment is one organization. Everyone who signs in works in it, and every connection, pipeline, job, role, team, alert channel and API key belongs to it. There is nothing to create or switch between.

The organization's name shows in the sidebar, and whoever holds the permission renames it under **Organization**. Inside the organization, [teams](#teams) decide who can use which connections. Groups that must not see each other's work at all run separate deployments.

![The Organization page: its name and the cloud credentials](./screenshots/organization.png)

### Cloud credentials

**Cloud credentials** are the organization's sign-ins to Azure and AWS. You set them up once under **Organization**, and a connection can then sign in with one instead of a database password (**Sign in with: Cloud credential**). [Cloud sign-in](./cloud-sign-in.md) covers setting up each cloud and checking it end to end.

A Postgres, Azure SQL, Azure Blob Storage or Azure Cosmos DB connection can sign in with a cloud credential:

- Azure Database for PostgreSQL, Azure SQL, Blob Storage and Cosmos DB sign in through Microsoft Entra.
- RDS or Aurora PostgreSQL signs in through IAM database authentication.

Only the public clouds are supported. The Azure Government, Azure China and AWS GovCloud sign-in hosts aren't.

![A new Azure cloud credential](./screenshots/cloud-credential-new.png)

**What a credential holds**

- **Azure:** a Microsoft Entra service principal, given as its directory (tenant) ID or domain, the app registration's client ID, and a client secret.
- **AWS:** an IAM access key ID and secret access key, a region, and optionally a role to assume.

Ferryman stores the secret encrypted, like a connection's password, and never shows it again. If you change the client ID or the access key ID, you need to enter the secret again.

**Test sign-in** signs in right away and shows the identity it signed in as:

- For Azure, the app and directory, from a token for Azure Resource Manager, which any service principal can get.
- For AWS, the ARN, from STS `GetCallerIdentity`, after assuming the role when one is set.

**Who can use and manage a credential**

- A new credential is for admins only. An admin can open it to chosen roles, or to every role that can create connections.
- Managing credentials needs the `cloud_credentials` permissions, which only Admin has by default. An API key can never hold them.
- You need the right to use a credential to give it to a connection. You also need it to change the host, port, user or any other setting of a connection that has one. Renaming the connection doesn't need it.
- You can't delete a credential that a connection uses.

**How a connection signs in with a credential**

Ferryman asks the cloud for a token for each connection it opens (a run, a test, a table list) and signs in with it, so nothing on the connection expires.

| Connection | How the token is used | Encryption required |
|---|---|---|
| Postgres | As the password | SSL mode `require` or stricter |
| Azure SQL | As an access token, with no user | Encrypt `yes`, with the certificate checked |
| Blob Storage and Cosmos DB | As a bearer token | Always HTTPS |

- An Azure token goes only to Azure's own hosts (`.postgres.database.azure.com`, `.database.windows.net`, `<account>.blob.core.windows.net`, `<account>.documents.azure.com`).
- A connection signs in with a password (or SAS token, or account key) or with a credential, never both. Switching to a credential deletes the connection's stored password, SAS token or key.
- When a cloud refuses the sign-in, the run fails (Failed, retried), as it does when a database is unreachable. It isn't a configuration error, because a secret renewed in the cloud fixes it.

### Secret stores

**Secret stores** are the organization's key vaults. A connection can read its password from a secret store by name, each time it connects, so the password never has to be stored in Ferryman. [Secret stores](./secret-stores.md) covers adding one and naming a secret on a connection.

## Users, roles and the audit log

A role says what someone may do. Two roles are built in, and admins can define more.

- **Admin** may do everything.
- **Member** may view, create, edit and operate pipelines and jobs, view and use connections, and view runs. A Member may not write a job's SQL steps, or use other columns in place of a key that a source table declares.
- **Custom roles** are defined by admins from individual permissions and given to users. The role editor shows each permission in plain words. You can delete a custom role once no user has it.

Some limits stop anyone from handing out more than they hold:

- You can't grant a permission that you don't hold.
- Only an Admin can make someone an Admin. Only an Admin can reset the password of an Admin, change an Admin's role or delete an Admin.
- You can't reset the password of, change the role of or delete a user whose role allows more than yours.

![The Users page](./screenshots/users.png)

![The Roles page: the built-in roles and a custom one](./screenshots/roles.png)

![Editing a custom role: its permissions in plain words](./screenshots/role-edit.png)

### Teams

A role says what someone may do. A **team** says which connections they may do it on. **Teams**, under Access, lists the organization's teams. A team has a name, a description and members, and a user can be in several teams.

A team does nothing by itself. It starts to matter when you restrict a [connection](#connections) or a [cloud credential](#organization) to it. From then on, only admins and the team's members can use that connection, and change or run the pipelines on it. What a member may do there still comes from their role, because a team never adds a permission.

Joining a team hands over everything that is restricted to it, so membership is guarded:

- Only an admin or someone already in the team can add a member, themselves included.
- Anyone who may edit teams can take a member out.
- Unless you are an admin, you can't reset the password of, change the role of or delete a user who is in a team that you are not in.
- A team can be deleted once no connection or cloud credential is restricted to it.
- Someone who is removed from the organization leaves its teams.

Seeing and managing teams are permissions of their own (`teams:view`, `teams:create`, `teams:update`, `teams:delete`). Admin has them, and a custom role can be given them.

An API key is never in a team. It uses a restricted connection only when the key lists that connection.

### Signing in and passwords

You sign in with an email and password. An email's case and surrounding spaces don't matter, so `Ann@Example.com` and `ann@example.com` are one user. After 5 failed attempts for one email from one address, Ferryman refuses further attempts for 15 minutes. IPv6 addresses that share their first 64 bits count as one address.

**Single sign-on.** With [single sign-on](./deployment.md#single-sign-on) set up, the sign-in page offers the organization's identity provider, and a user signs in there when their email matches.

- You still add a user here first, with a role and a password.
- If the deployment allows password sign-in for only a few accounts, everyone else's password is kept, but they can't sign in with it.
- The audit log's sign-in events say which way each sign-in was made (a password or single sign-on).

**Changing your own password.** Anyone signed in can change their own password with **Change password**, in the account menu that opens from their email at the foot of the sidebar.

- It asks for the current password. Wrong current passwords count toward the sign-in limit above.
- It then signs you out everywhere, this session included, and you sign in again with the new password.
- An admin can't reset their own password from the Users page, because that page doesn't ask for the current one.

**Resetting or deleting a user.** Resetting a user's password signs them out everywhere. The API keys that a user created keep working after you delete the user or reset their password. Both dialogs name those keys and link to them.

### The audit log

The **audit log** records who did what to which object: sign-ins, and every change to connections, pipelines, runs, users, roles, teams, alert channels, API keys, cloud credentials and the organization's name.

**What an event records**

- An update records which fields changed, never their values. A team's update also records who joined and who left.
- Reads and failed sign-ins are not recorded.
- Every event names what it was about, as it was called when the event happened. A renamed or deleted object therefore still reads as it did.
- A run is named for its pipeline, and a job run for its job.

**Reading the log**

- You can filter the log by area, by who acted, by part of the target's name and by a range of days, **From** and **To**, as on the Runs page.
- A pipeline, connection, job, role or team that still exists is linked to its page. A run links to its pipeline, and a job run links to that run.
- **Download CSV** saves every event that the filters match, up to the newest 10,000. Narrow the dates for more.

![The audit log](./screenshots/audit.png)

## API keys

Scripts and CI call the API with an API key. So does the `ferryman` command, which writes the connections and pipelines out [as files](./files.md).

Under **API keys**, choose a name, the permissions the key gets and when it expires (1 to 365 days, 90 by default). Ferryman shows the key once and stores only its SHA-256.

![The API keys page](./screenshots/api-keys.png)

![A new API key: its expiry, permissions and allowed addresses](./screenshots/api-key-new.png)

### What a key is and what it may do

- **It belongs to the organization**, not to the person who created it, so automation keeps working after that person leaves. The list shows who created each key and can be filtered by creator.
- **Its permissions are its own**, fixed when it is created. A key never gets more than its creator holds.
- **It can't manage access.** A key never gets permissions to manage users, roles, other keys, the organization or cloud credentials, so a leaked key can't leave access behind once it is revoked.
- **Audit:** The audit log records what a key does as "API key &lt;name&gt;".

### Rotating, revoking and expiry

- **Rotate** gives a key a new secret and a new expiry under the same name and permissions. The old secret stops working at once, so update everything that uses it.
- **Revoke** deletes the key, and it stops working at once.
- **Expiry:** The page marks a key two weeks before it expires, and Ferryman sends the alert channels one alert. A key made to last two weeks or less is meant to be short-lived, so Ferryman never warns about it.

### Limits on a key

**Restricted connections.** A key can use a restricted connection only if the connection is on the key's list. Unrestricted connections don't need listing.

- You list connections when you make the key. Only connections that the key's maker can use may be listed.
- A connection joins the list when the key itself creates it restricted, or restricts it while the key may use it. In both cases the key gave the credentials or could already use them.
- Rotating a key keeps the list, minus any connection deleted since and any that the person rotating the key may not use.

**Allowed addresses.** You can limit a key to addresses and ranges (`203.0.113.0/24`, one per line). From anywhere else, the key gets `403`. With an empty list, it works from any address.

- Unlike the key's permissions, the list can be changed later, with the key's **Edit addresses** button, by anyone who could make the key. That includes the use of every connection the key lists.
- The address is the client's, as forwarded by the proxies in `FERRYMAN_TRUSTED_PROXIES`.

**Rate limit.** Each key may make `FERRYMAN_API_KEY_RATE_LIMIT` requests a minute (600 by default). Past that, it gets `429` with `Retry-After`.

### Calling the API

Send the key in an `Authorization` header. Through the web app, the API is under `/api`:

```bash
curl -H "Authorization: Bearer drk_…" https://ferryman.example.com/api/pipelines
curl -X POST -H "Authorization: Bearer drk_…" https://ferryman.example.com/api/pipelines/<pipeline id>/runs
```

Starting a run answers with the run, including its `id`. Read the run again at `/api/runs/<run id>` until its `status` is `SUCCEEDED`, `FAILED`, `CANCELED` or `CONFIG_ERROR`.

The run lists (`/api/runs`, `/api/pipelines/<pipeline id>/runs`) take these filters:

| Parameter | What it keeps |
|---|---|
| `queued_after`, `queued_before` | Runs queued from the first time up to, but not including, the second. Both are ISO 8601, and UTC when no offset is given. |
| `status` | Runs with that status. It may be repeated. |
| `min_rows` | Runs that read at least that many rows. |
| `min_seconds` | Runs that worked at least that long, from start to finish. |

**How Ferryman reads the header.** Ferryman reads only `Authorization: Bearer drk_…` as a key.

- It judges such a request by the key alone and ignores a session cookie.
- The request needs no `X-Requested-With` header, which every other state-changing request must carry.
- Any other `Authorization` header, such as one that a login proxy adds, is ignored, and the session decides.
- Keys start with `drk_`, so you can give a secret scanner that pattern.

### The API's own documentation

The API describes itself in three places:

| Address | Through the web app | What it is |
|---|---|---|
| `/openapi.json` | `/api/openapi.json` | The API's description |
| `/docs` | `/api/docs` | Interactive documentation |
| `/redoc` | | A reference to read |

All three are open without signing in, and they describe the API, not your deployment. The two pages load nothing from another site, because Swagger UI and ReDoc ship in the API image.

**Try it out** on the interactive page sends requests with your browser session, so it can read but can't change anything. A state-changing request needs the `X-Requested-With` header, which the documentation page doesn't send, and the page has no field to enter an API key.
