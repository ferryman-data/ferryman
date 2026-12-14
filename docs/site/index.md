# Ferryman

Ferryman copies tables between databases on a schedule. You describe each copy as a **pipeline** in a web UI. A pipeline copies one table from a *source* connection to a *destination* connection, and sets how to read the table, how to write it, and when to run. Ferryman runs the pipeline, keeps the destination up to date, and shows you every run with its counts and its errors.

- **Three ways to read a table.** A pipeline can copy the whole table, read incrementally past a cursor column, or read only the table's changes. Changes come from change data capture (CDC) on the Postgres write-ahead log, from a Delta table's change data feed, or from SQL Server's change tracking.
- **Safe to retry.** Delivery is at-least-once, and every write is idempotent on the table's primary key, so a retry never produces duplicate rows.
- **No broker.** The job queue lives in the control-plane Postgres database, so you don't run Celery, Redis or a message broker.
- **Monitored.** Runs update live in the UI. Failures and missed SLAs go to Slack or any webhook, and every process exports Prometheus metrics.
- **One organization, with access control.** Built-in and custom roles control permissions, and teams control who can use which connections. There is an audit log, and there are API keys for automation. Ferryman stores connection passwords and webhook URLs encrypted (Fernet), and the API never returns them.

![The Overview page: record totals, run outcomes and the chart of runs in the window](./screenshots/overview.png)

## How it works

Everything Ferryman knows lives in one Postgres database, the **control plane**. It holds your pipelines and connections, every run, the encrypted secrets, and the queue of runs waiting to start. The API, the scheduler and the workers never call one another. Each of them reads and writes that database.

<figure class="diagram system">
<svg viewBox="0 0 920 276" role="img" aria-labelledby="sys-title sys-desc">
<title id="sys-title">Ferryman's parts and how they connect</title>
<desc id="sys-desc">People use the web app and scripts use an API key, both through the API. The API, the scheduler and the workers all read and write the control-plane Postgres database, which holds pipelines, runs, the run queue, encrypted secrets, and users, roles and the audit log. The scheduler queues runs there; workers claim them, read from the source database and write to the destination database.</desc>
<defs>
<marker id="sys-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path class="head" d="M0,0 L10,5 L0,10 z"/></marker>
<marker id="sys-arrow-data" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path class="head data" d="M0,0 L10,5 L0,10 z"/></marker>
</defs>
<rect class="box" x="16" y="48" width="140" height="60" rx="8"/>
<text class="title" x="86" y="74" text-anchor="middle">Web app</text>
<text class="sub" x="86" y="93" text-anchor="middle">people, in a browser</text>
<rect class="box" x="16" y="172" width="140" height="60" rx="8"/>
<text class="title" x="86" y="198" text-anchor="middle">Scripts and CI</text>
<text class="sub" x="86" y="217" text-anchor="middle">with an API key</text>
<rect class="box" x="196" y="48" width="120" height="184" rx="8"/>
<text class="title" x="256" y="135" text-anchor="middle">api</text>
<text class="sub" x="256" y="154" text-anchor="middle">FastAPI</text>
<path class="box hub" d="M356,62 a100,14 0 0,1 200,0 v156 a100,14 0 0,1 -200,0 z"/>
<path class="line" d="M356,62 a100,14 0 0,0 200,0"/>
<text class="title" x="456" y="104" text-anchor="middle">Control-plane Postgres</text>
<text class="sub" x="456" y="130" text-anchor="middle">pipelines and connections</text>
<text class="sub" x="456" y="150" text-anchor="middle">runs, and the run queue</text>
<text class="sub" x="456" y="170" text-anchor="middle">encrypted secrets</text>
<text class="sub" x="456" y="190" text-anchor="middle">users, roles, audit log</text>
<rect class="box" x="636" y="48" width="116" height="60" rx="8"/>
<text class="title" x="694" y="74" text-anchor="middle">scheduler</text>
<text class="sub" x="694" y="93" text-anchor="middle">schedules, retries</text>
<rect class="box" x="636" y="152" width="116" height="80" rx="8"/>
<text class="title" x="694" y="180" text-anchor="middle">workers</text>
<text class="sub" x="694" y="199" text-anchor="middle">one or more,</text>
<text class="sub" x="694" y="215" text-anchor="middle">run the pipelines</text>
<path class="box store" d="M800,132 a56,8 0 0,1 112,0 v40 a56,8 0 0,1 -112,0 z"/>
<path class="line" d="M800,132 a56,8 0 0,0 112,0"/>
<text class="title" x="856" y="158" text-anchor="middle">Source</text>
<text class="sub" x="856" y="174" text-anchor="middle">database</text>
<path class="box store" d="M800,212 a56,8 0 0,1 112,0 v40 a56,8 0 0,1 -112,0 z"/>
<path class="line" d="M800,212 a56,8 0 0,0 112,0"/>
<text class="title" x="856" y="238" text-anchor="middle">Destination</text>
<text class="sub" x="856" y="254" text-anchor="middle">database</text>
<path class="line" d="M156,78 H194" marker-end="url(#sys-arrow)"/>
<path class="line" d="M156,202 H194" marker-end="url(#sys-arrow)"/>
<path class="line" d="M318,140 H354" marker-start="url(#sys-arrow)" marker-end="url(#sys-arrow)"/>
<path class="line" d="M636,78 H558" marker-end="url(#sys-arrow)"/>
<text class="note" x="597" y="70" text-anchor="middle">queues runs</text>
<path class="line" d="M634,192 H558" marker-start="url(#sys-arrow)" marker-end="url(#sys-arrow)"/>
<text class="note" x="597" y="184" text-anchor="middle">claims runs</text>
<path class="line data" d="M800,166 H754" marker-end="url(#sys-arrow-data)"/>
<text class="note" x="776" y="158" text-anchor="middle">reads</text>
<path class="line data" d="M752,222 H798" marker-end="url(#sys-arrow-data)"/>
<text class="note" x="776" y="214" text-anchor="middle">writes</text>
</svg>
</figure>

| Component | What it does | Entry point |
|---|---|---|
| `web/` | The UI: connections, the pipeline wizard, pipeline and run monitoring, alerts, users, roles, API keys and the audit log. React 19, TypeScript, Vite. | `npm run dev` |
| `engine/` API | Everything the UI does, over HTTP. FastAPI. | `ferryman-api` |
| `engine/` scheduler | Turns schedules and retries into queued runs, checks SLAs, sends alerts and purges old history. | `ferryman-scheduler` |
| `engine/` worker | Claims queued runs and executes them. It extracts, stages, then merges into the destination. | `ferryman-worker` |
| Control-plane Postgres | Ferryman's own state and its job queue. | |

A run goes through the steps below. Each step is a status that you see on the run in the web app.

<figure class="diagram journey">
<svg viewBox="0 0 904 300" role="img" aria-labelledby="run-title run-desc">
<title id="run-title">A run, from queued to succeeded, and what happens when it fails</title>
<desc id="run-desc">A run is queued when its schedule says it is due or when you press Run now. It waits as QUEUED, is CLAIMED by one worker and by no other, RUNNING while it reads the source into a staging table, STAGED once every row is staged, the destination's rows not yet changed, MERGING into the destination on the primary key, and SUCCEEDED, its counts and the place it read to kept. If any step from CLAIMED on fails, the run is FAILED and retried as a new run after 1, 2, then 4 minutes, 3 times by default; a misconfiguration is CONFIG_ERROR, which stops and is never retried.</desc>
<defs>
<marker id="run-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path class="head" d="M0,0 L10,5 L0,10 z"/></marker>
<marker id="run-arrow-fail" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path class="head fail" d="M0,0 L10,5 L0,10 z"/></marker>
<marker id="run-arrow-stop" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path class="head stop" d="M0,0 L10,5 L0,10 z"/></marker>
</defs>
<g class="note" text-anchor="middle">
<text x="72" y="68">Its schedule says</text><text x="72" y="84">it's due, or you</text><text x="72" y="100">press Run now</text>
<text x="192" y="68">Waits in the</text><text x="192" y="84">control-plane</text><text x="192" y="100">database</text>
<text x="322" y="68">One worker takes</text><text x="322" y="84">it, and no other</text><text x="322" y="100">worker can</text>
<text x="452" y="68">Reads the source</text><text x="452" y="84">into a staging</text><text x="452" y="100">table</text>
<text x="582" y="68">Every row staged;</text><text x="582" y="84">the destination's</text><text x="582" y="100">rows untouched</text>
<text x="712" y="68">Merged into the</text><text x="712" y="84">destination on</text><text x="712" y="100">its primary key</text>
<text x="842" y="68">Done. Its counts</text><text x="842" y="84">and the place it</text><text x="842" y="100">read to are kept</text>
</g>
<circle class="start" cx="72" cy="138" r="7"/>
<rect class="state" x="140" y="120" width="104" height="36" rx="18"/>
<text class="state-name" x="192" y="142" text-anchor="middle">QUEUED</text>
<rect class="state" x="270" y="120" width="104" height="36" rx="18"/>
<text class="state-name" x="322" y="142" text-anchor="middle">CLAIMED</text>
<rect class="state" x="400" y="120" width="104" height="36" rx="18"/>
<text class="state-name" x="452" y="142" text-anchor="middle">RUNNING</text>
<rect class="state" x="530" y="120" width="104" height="36" rx="18"/>
<text class="state-name" x="582" y="142" text-anchor="middle">STAGED</text>
<rect class="state" x="660" y="120" width="104" height="36" rx="18"/>
<text class="state-name" x="712" y="142" text-anchor="middle">MERGING</text>
<rect class="state ok" x="790" y="120" width="104" height="36" rx="18"/>
<text class="state-name" x="842" y="142" text-anchor="middle">SUCCEEDED</text>
<path class="line" d="M79,138 H138" marker-end="url(#run-arrow)"/>
<path class="line" d="M244,138 H268" marker-end="url(#run-arrow)"/>
<path class="line" d="M374,138 H398" marker-end="url(#run-arrow)"/>
<path class="line" d="M504,138 H528" marker-end="url(#run-arrow)"/>
<path class="line" d="M634,138 H658" marker-end="url(#run-arrow)"/>
<path class="line" d="M764,138 H788" marker-end="url(#run-arrow)"/>
<path class="line fail" d="M322,156 V176 M452,156 V176 M582,156 V176 M712,156 V176 M322,176 H712 M582,176 V232"/>
<path class="line fail" d="M582,232 H406" marker-end="url(#run-arrow-fail)"/>
<text class="note" x="494" y="224" text-anchor="middle">any other error</text>
<path class="line stop" d="M582,232 H758" marker-end="url(#run-arrow-stop)"/>
<text class="note" x="670" y="224" text-anchor="middle">a misconfiguration</text>
<rect class="state fail" x="300" y="214" width="104" height="36" rx="18"/>
<text class="state-name" x="352" y="236" text-anchor="middle">FAILED</text>
<rect class="state stop" x="760" y="214" width="120" height="36" rx="18"/>
<text class="state-name" x="820" y="236" text-anchor="middle">CONFIG_ERROR</text>
<path class="line fail" d="M300,232 H192 V158" marker-end="url(#run-arrow-fail)"/>
<g class="note" text-anchor="middle">
<text x="300" y="274">Retried as a new run after 1, 2,</text><text x="300" y="290">then 4 minutes: 3 times by default</text>
<text x="820" y="274">Stops: fix the pipeline.</text><text x="820" y="290">Never retried</text>
</g>
</svg>
</figure>

### How a run writes and retries

A run first writes its rows to a staging table. The destination table's data changes only in the final merge, although the table's structure is reconciled at the start of the run. Every write is keyed on the table's primary key, so a retried run never duplicates a row.

Each pipeline can set its own retries and their delays. If a worker stops mid-run, Ferryman notices the missing heartbeat, reclaims the run and retries it.

### Schedules

A pipeline has one of four schedules. Ferryman has no cron expressions.

| Schedule | In the API | When the pipeline runs |
|---|---|---|
| **Fixed interval** | `FIXED_INTERVAL` | Every N. |
| **Freshness SLA** | `SLA_DRIVEN` | To keep the data no staler than a target. |
| **At set times** | `TIME_OF_DAY` | At times of day in a time zone. |
| **Manual** | `MANUAL` | Not on a schedule. |

The shortest interval is one minute (60 seconds in `schedule_config`), and so is the shortest minimum time between runs under a freshness SLA. The API refuses a shorter value. A pipeline that was saved with a shorter value before that limit keeps its schedule until you next change the schedule.

### At set times

**At set times** runs a pipeline at up to 24 times of day. For example, a pipeline can run at 02:00, after a nightly batch, or at 07:00 on weekdays, before people open a report.

You choose three things:

| Choice | In `schedule_config` | Values |
|---|---|---|
| The times, on a 24-hour clock | `times` | A list of `HH:MM`. |
| The time zone the times are read in | `time_zone` | An IANA name such as `America/Chicago`, or `UTC`. |
| The days of the week | `days` | `mon` to `sun`. Leave it out to run every day, which is the default. |

The schedule behaves as follows:

- **First run.** A new pipeline waits for its first set time. **Run now** runs it sooner.
- **Missed times.** A set time can pass while the scheduler is down, while the pipeline or its connection is paused, or while the previous run is still going. The pipeline then runs once, as soon as it can. If several set times were missed, they become one run, recorded with the first time that was missed.
- **Changed times.** When you change the times, only times after the change run. If you add 14:00 at 15:00, the pipeline first runs at 14:00 tomorrow.
- **Daylight saving.** The times follow the zone's clock through daylight saving. If the clocks skip a set time in spring, the pipeline runs once, later by the amount the clocks moved, which is 24 hours after the previous day's run. If a set time happens twice in autumn, the pipeline runs once, the first time.
- **Alerts.** A pipeline that doesn't run at its set time raises no alert of its own. A run that fails for good raises an alert, as on any schedule.

## License

Ferryman is licensed under the [Apache License 2.0 with the Commons Clause](https://github.com/ferryman-data/ferryman/blob/master/LICENSE). Its source is public and it is free to use. However, the Commons Clause makes it source-available, not open source as the Open Source Initiative defines it.

- **You may** use, copy, change and run Ferryman at no cost, for yourself or inside a business of any size, including on production data.
- **You may** charge for consulting on Ferryman, such as installing, configuring or integrating it for someone. The license file adds that permission to the standard clause.
- **You may not** sell it. Selling means charging for a product or service whose value comes entirely or substantially from Ferryman itself, whether the charge is for the software or for hosting it for others.

This is a summary. The license file is what holds.
