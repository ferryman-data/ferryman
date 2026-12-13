# Product: who Ferryman is for, and which connectors come next

## The target is data teams loading a warehouse (2026-11-19)

- **Asked for:** a look at Ferryman as someone who had just come across it would see it: how usable it is, and how likely a team is to adopt it. The review read the guide and the repository; it did not run the stack.
- **What it found:** the copy path, the queue and the guide stood up well. What stopped an evaluator lay elsewhere: no license (#304), sign-in by email and password only, no warehouse among the destinations, pipelines made only one at a time in the web app, and a connector list that fits Azure and SQL Server shops and few others. It filed #422 to #431.
- **The question it could not answer:** the order of that backlog depends on who Ferryman is for. For teams copying between operational databases on Azure, a warehouse destination is one item among several. For data teams loading a warehouse, it comes before almost everything.
- **Decided by the maintainer:** the target is data teams loading a warehouse.
- **What follows:**
  - A warehouse destination (#423) is a prerequisite, not an enhancement: when this was written no destination was a warehouse, so the intended user could not use Ferryman for its main purpose. The Delta destination on Azure Blob Storage is the nearest thing, for a team whose warehouse reads Delta tables.
  - The backlog's order is on #335: the deployment page's stale version (#429), single sign-on (#422), the warehouse destination (#423), pipelines for many tables at once (#426), runs at set times of day (#430), pipelines kept in files (#425), MySQL and Amazon S3 (#424), a Helm chart (#427), jobs (#213), transformations (#431), and Postgres CDC through pgoutput (#428) last.
  - Transformations (#431) likely shrink: these teams mostly transform in the warehouse with a tool of their own, so starting that tool after a job may be all Ferryman needs to do.
- **The guide and the README still say "copies tables between databases".** That is what Ferryman does today. The wording changes when #423 ships, not before: a page that names a warehouse before one can be written to promises what isn't there.
- **The license** stays undecided while the repository is private (#304).

## Snowflake is the first warehouse, and the connectors grow to the most commonly used platforms (2026-11-19)

- **Decided by the maintainer:** Snowflake is the first warehouse destination (#423). Google BigQuery, Databricks and Amazon Redshift follow, in an order not yet set.
- **The direction beyond those:** the most commonly used platforms on Azure and AWS, and GCP after, not every platform each cloud offers. The maintainer's list: SQL Server, MySQL, PostgreSQL, Azure Cosmos DB, Amazon DynamoDB, Azure Blob Storage, Amazon S3, SFTP/FTP, "and probably a few more". No order was set with it.
- **Where the connectors stood:** sources for PostgreSQL, SQL Server / Azure SQL, Azure Blob Storage (files and Delta tables) and Azure Cosmos DB; destinations for PostgreSQL, SQL Server / Azure SQL and a Delta table on Azure Blob Storage. So four of the list's eight exist. MySQL and Amazon S3 are #424, DynamoDB #432 and SFTP #433.
- **Reach on each cloud:** PostgreSQL signs in with Azure or AWS cloud credentials, so the managed PostgreSQL services of both are reachable today. GCP's managed databases are PostgreSQL, MySQL and SQL Server, so the list would reach them without a connector of GCP's own, apart from BigQuery; nothing on GCP was tried.
- **What the review said of the cost, for whoever plans this:**
  - Each connector so far took many rounds to get right. The project review of 2026-11-11 filed dozens of connector faults against these few (#324 to #334 and #255 to #263 among them), and the Azure paths are still not checked against real accounts (#110, #244).
  - A warehouse has no local container, so each one needs a real account in CI, or tests against a fake that prove less. MySQL and SFTP have containers; S3 and DynamoDB have local stand-ins, which are not the real service.
  - Every connector is a row in the strategy matrix and its contract, a section of the guide's Connectors page, its own limits, and an optional dependency in the images.
  - The review recommended one set of tests every source and every destination must pass, before the count grows much past the first warehouse. It doesn't exist yet and wasn't decided; it is #434.
- **Raised by the review, not decided:**
  - DynamoDB is likely a source only, as Cosmos DB is and for the same reason (`engine-data.md`, "Azure Cosmos DB as a source"): staging and merging assume tables, columns and transactions across rows.
  - Plain FTP sends its password and the data unencrypted. The review recommended SFTP, and FTPS if asked for, and no plain FTP.
  - S3, SFTP and Blob Storage are all folders of files; whether they share the Blob Storage connector's file reading or each repeats it is #424's question, widened.
- **Not decided:** how Snowflake's rows are staged (its bulk load from files, or inserts), how it signs in, its type mapping, and how it is tested. These are #423's open questions.

## The license is Apache 2.0 with the Commons Clause (2026-11-27)

- **Decided by the maintainer** (#304, which found no license: nobody outside had the right to use the published images): the Apache License 2.0 with the "Commons Clause" License Condition v1.0, in `LICENSE` at the root. The licensor it names is the maintainer, by legal name.
- **The aim:** anyone, a business included, uses Ferryman at no cost; nobody sells it, or a service built mainly on it.
- **What that costs, known when it was chosen:**
  - It is not open source as the Open Source Initiative defines it, so the README and the guide say "source-available" and never "open source".
  - The clause's "Sell" names fees for hosting and for consulting or support. Its authors' FAQ (commonsclause.com) says consulting is allowed, but the FAQ is not part of the license. The maintainer wants consulting allowed, so `LICENSE` adds a permission after the clause, which is left as published: consulting for a fee is permitted, the software itself and hosting of it are not. The permission's wording is ours and no lawyer has read it. It says nothing of paid support apart from consulting, which stays under the clause.
  - "Substantially" is not defined by the clause, and no court has read it. A product that only includes Ferryman among much else is a judgment call.
- **Where the name is written:** the combination has no SPDX id, so `engine/pyproject.toml` and the images' `org.opencontainers.image.licenses` label (set in `release.yml`, since GitHub detects no id for the file) say `LicenseRef-Apache-2.0-with-Commons-Clause`, never `Apache-2.0`. The two `package.json` files are private and point at the file (`SEE LICENSE IN`), npm's form for a license without an id.
- **The engine carries the terms:** `engine/LICENSE` is a copy of the root file (a build sees only `engine/`), named by `license-files`, so the installed package in the three engine images holds it; `tests/test_license.py` fails when the two differ (Copilot's review of the pull request).
- **Not done here:** the web image doesn't carry the license file; its label and the guide name it. No contributor agreement exists: a contribution from anyone else comes under Apache 2.0's section 5, which doesn't let the maintainer relicense it later. Worth settling before the first outside pull request.
- **#304's other items** (security policy, templates, code owners) stay open.

## Outside contributions come in under plain Apache 2.0 (2026-11-27)

- **The gap,** named when the license was chosen (above): with no agreement, a contribution comes under Apache 2.0's section 5, on the terms of "this License", which here includes the Commons Clause. The contributor is then the licensor of their part: the maintainer could change the license of that part only with their consent, and the clause would arguably bind the maintainer too for it.
- **Why that matters here:** the consulting permission in `LICENSE` is our own wording, unread by a lawyer, so the license is more likely than most to be edited. One contributor who can't be found would hold every later version to today's text.
- **Chosen:** `CONTRIBUTING.md` says a contribution is licensed to the licensor, and to everyone who receives it from the project, under the Apache License 2.0 without the clause, and that the licensor may distribute it under the project's license as it is or as it becomes. The pull request template's last box confirms it and that the author has the right to submit. Inbound terms broader than the outbound ones are what lets the project's license move.
- **Considered:**
  - *A signed contributor license agreement with a bot:* the strongest record and the same freedom. It needs a third-party app installed on the repository and a signature from each contributor, which turns some away. Worth moving to if contributions become frequent or a company wants to contribute at scale.
  - *The Developer Certificate of Origin alone* (`Signed-off-by`): it certifies the right to contribute, under the project's license as it stands. It does not let the license change.
  - *Nothing:* the gap above, with no record.
- **What it is not:** a statement in a file and a ticked box are weaker evidence than a signature, and no lawyer has read this wording either. It also does not reach back: every commit before this date is the maintainer's own or a bot's (the history's authors were listed on this date: the maintainer under two GitHub names, Claude, GitHub's merge commits, `github-actions[bot]` and `dependabot[bot]`), so nothing earlier needs it.

## Chains are jobs, transforms are SQL steps (2026-11-28)

- **Decided by the maintainer** (#213, #431): a job of ordered steps, and SQL on a destination connection as a step. The reasons and what was considered are in `engine-execution.md` under the same date.
- **Why SQL and not dbt:** the user this is built for loads a warehouse and then rebuilds a few tables from what landed. That is a statement or five, and the connection that wrote the tables can run them. dbt is the right tool past that size, and a team that has it already has something to run it.
- **Left out:** parallel steps (added 2026-11-29: `engine-execution.md`, "A job's steps can run side by side"), a step that runs on failure, dbt, a webhook step, parameters in SQL (the run's date, an earlier step's counts), resuming a failed job run from the step that failed, and jobs in the `ferryman` command's files.

## A job's SQL steps take parameters (2026-12-02)

- **Decided by the maintainer** (#582), reversing "parameters in SQL" in the left-out list above. The user loads a day and rebuilds that day's summary: without a value from the run, the SQL has to work the day out again from the tables, or be edited by hand.
- **What a step can name:** the run's id, scheduled time and start; an earlier pipeline step's row counts, times and watermarks; an earlier SQL step's rows affected and times; and parameters the job defines, each a name, a type (text, whole number, number, date, date and time, true or false) and a default.
- **Defining a parameter needs `jobs:sql`; giving a run a value needs `jobs:operate`.** Accepted on purpose: whoever may run a job chooses which rows its `WHERE` matches, never what the SQL is. An author who wants a value fixed writes it into the SQL.
- **A retry reuses the retried run's values,** and a run from a step is refused when a step it would run needs a value from one it skips. Guessing a value, or sending NULL for it, would run SQL its author did not write.
- **Left out:** a destination table's name as a parameter (a parameter is a value, never a name); a SQL step's result row as a parameter; secret parameters (a value shows on the run's page); parameters a pipeline takes; any templating beyond a value.
- **How a value reaches the database** is in `engine-execution.md` under the same date.

## The target is the self-hosted database and file replicator (2026-12-12)

- **Reverses** "The target is data teams loading a warehouse" and the "Snowflake is the first warehouse" order above (both 2026-11-19).
- **Asked for:** an assessment of the project as it stood at 0.67.0 (master `556d444`), read-only.
- **What it found:** the record and the product pointed in different directions. Snowflake was ranked first, and was the one destination with no read by batches (`destinations/snowflake.py` has no `write_batch`), no row in the benchmark and no account in CI. The performance work of the three weeks before went to PostgreSQL, SQL Server, MySQL, Parquet folders and Delta, and the depth is there and on Azure: Entra sign-in, change tracking, typed bulk copy, the Cosmos and Blob change feeds, Key Vault. One warehouse and no application sources is a 4 of 10 fit for warehouse loading; the same product is an 8 as a replicator.
- **Decided by the maintainer:** the target is teams that replicate databases and files on their own infrastructure and need every row accounted for. What sets Ferryman apart is said in that order: it does not duplicate or lose a row without saying so; roles, single sign-on, the audit log and change capture cost nothing; it runs as four containers and a PostgreSQL.
- **What follows:**
  - Connectors are weighed by that user: PostgreSQL, SQL Server, MySQL, files and Delta tables first. Next, by the maintainer's earlier picks: a plain Parquet destination (#626), Iceberg (#625), MongoDB (#623), Google Cloud Storage (#624).
  - Snowflake stays a destination, on records. No read by batches is built for it, and no further warehouse, until a standing account exists to test one on.
  - Application sources (Salesforce, Stripe) are not built.
  - Accuracy comes before reach: a place where the product writes first and reports after is a fault. The first one fixed under this decision is an edit that makes a column lose data (`engine-data.md`, 2026-12-12).
  - The order of work accepted with it: the lossy-edit check, a wider benchmark (Delta, Parquet folders, a change read), full loads split and read in parallel, PostgreSQL CDC through pgoutput (#428), then MySQL by GTID.
- **Not changed here:** the license, the repository's visibility and the release pace, which the maintainer moves when the product is where they want it.
