# Benchmark

This page shows how fast Ferryman copies a table, and whether the destination ends up holding what the source holds. One script in the repository makes a fixed table, copies it through Ferryman, times each run, and then compares every row and every value in the destination with the source. You can run it yourself, on containers it starts or on servers of your own.

The numbers on this page come from that script. They say how one machine did, so read them next to [the machine](#the-machine-and-versions) they were measured on.

## What it measures

Each benchmark copies one table, `orders`, from a source to a destination five times, and seven times from a source whose changes the script can follow:

| Run | Pipeline | What it reads |
|---|---|---|
| Full load into an empty table | `FULL_LOAD`, `MERGE` | Every row. The destination table doesn't exist yet. |
| Full load again, nothing changed | the same | Every row again. Every one is already in the destination, so the merge writes none. |
| Incremental, first run | `INCREMENTAL` on `updated_at`, `MERGE`, into a second table | Every row, since it has no watermark yet. |
| Incremental, 2% changed | the same | Only the rows past its watermark, after 1% of the source's rows were updated and another 1% added. |
| Full load, 2% changed | the first pipeline | Every row, of which 2% are new or changed. |
| Change read, first run | `CHANGE_TRACKING` (SQL Server) or `CDC` (MySQL's binary log), `MERGE`, into a third table | Every row: a change read with no place yet reads the whole table. It runs before the source's rows change. |
| Change read, 2% changed | the same | Only the changes since its first run: 1% of the rows updated, 1% added. |

The two change reads run only from SQL Server and MySQL. A source of Parquet files is a folder of files of 100,000 rows each, and its incremental pipeline follows the files' modified time. Files are never rewritten there, so the change is 1% more rows in a new file, and "2% changed" reads 1% of the rows.

A run's time is the whole run, as a worker executes it: connect to both databases, read the source's columns, prepare the destination table, read, stage, merge and record the result. Rows a second is the rows the run read over that time.

The runs go through the engine's own run code and the same connectors a deployment uses, one run at a time. The script doesn't start the API, the scheduler or a worker process, and it keeps the run records in a SQLite file where a deployment has its control-plane PostgreSQL. A run's time therefore leaves out the wait in the queue, which is up to a worker's poll interval (five seconds unless you change it), and the worker's heartbeat.

## The table

`orders` has 14 columns, the kinds a business table usually holds:

| Column | PostgreSQL | SQL Server | MySQL |
|---|---|---|---|
| `id` (the key) | `bigint` | `bigint` | `bigint` |
| `customer_id` | `integer` | `int` | `int` |
| `status` | `varchar(16)` | `nvarchar(16)` | `varchar(16)` |
| `email` | `varchar(120)` | `nvarchar(120)` | `varchar(120)` |
| `customer_name` | `text` | `nvarchar(200)` | `varchar(200)` |
| `amount` | `numeric(12,2)` | `decimal(12,2)` | `decimal(12,2)` |
| `quantity` | `integer` | `int` | `int` |
| `discount` | `double precision` | `float` | `double` |
| `is_gift` | `boolean` | `bit` | `tinyint(1)` |
| `created_at` | `timestamptz` | `datetimeoffset(6)` | `timestamp(6)` |
| `updated_at` (indexed) | `timestamp` | `datetime2(6)` | `datetime(6)` |
| `ship_date` | `date` | `date` | `date` |
| `reference` | `uuid` | `uniqueidentifier` | `char(36)` |
| `note` | `text` | `nvarchar(max)` | `text` |

In Parquet files the columns have the types Ferryman reads as PostgreSQL's (a `decimal(12,2)`, a timestamp in UTC and one without a zone, both in microseconds), with `reference` as text. A Delta table's columns are the ones Ferryman gives it for the source's.

Every value is worked out from the row's `id` by arithmetic, with nothing random, so the table is the same on every machine and on every source. A row is about 250 characters as text.

The values are chosen to catch a careless copy. A quarter of the notes are `NULL`, and so are some discounts and ship dates. Other notes are an empty text, the text `NULL`, text with quotes, commas, tabs, line breaks and backslashes, and text with a space at each end. Names and notes hold accented letters, Chinese characters and an emoji. Amounts are negative in places, discounts are floating-point numbers with 16 or 17 significant digits, and both times carry microseconds.

## The check

After the runs, the script reads the source table and each destination table (two, or three with a change read) in key order and compares them row by row and value by value. It reads them with the databases' own drivers (psycopg2, pyodbc and PyMySQL), Parquet files with pyarrow and a Delta table with the deltalake library, not with Ferryman's connectors, so a mistake in how Ferryman reads a value can't hide itself.

Values are compared as what they are, whatever type each database holds them in. A time with a zone is compared as an instant, a number by its value, text character for character, and `NULL` only equals `NULL`. A float must be the same float to the last bit.

The check counts rows the destination lacks, rows it has that the source doesn't, and rows with any value different. It names the first few and the columns that differ. The script exits with an error unless all three counts are zero for every table. It also prints a fingerprint of the source's rows (a SHA-256 over them), so two people can tell that they measured the same data.

## Results

Each cell is the rows a second and, under it, the run's whole time. The incremental run that reads 2% of the table shows only its time, since most of it is the run's fixed cost. Peak memory is the most memory the script's process held during the runs.

**In every benchmark below, every destination table matched the source: no row missing, none unexpected, none different.**

### 1,000,000 rows

| Source and<br>destination | Full load,<br>empty table | Full load,<br>nothing changed | Incremental,<br>first run | Incremental,<br>2% changed | Full load,<br>2% changed | Peak<br>memory |
|---|---:|---:|---:|---:|---:|---:|
| PostgreSQL to<br>PostgreSQL | 88,268<br>11.3&nbsp;s | 89,111<br>11.2&nbsp;s | 82,158<br>12.2&nbsp;s | 1.0&nbsp;s | 78,301<br>12.9&nbsp;s | 341&nbsp;MB |
| PostgreSQL to<br>SQL Server | 40,203<br>24.9&nbsp;s | 34,325<br>29.1&nbsp;s | 46,042<br>21.7&nbsp;s | 2.5&nbsp;s | 37,314<br>27.1&nbsp;s | 368&nbsp;MB |
| PostgreSQL to<br>a Delta table | 103,219<br>9.7&nbsp;s | 139,136<br>7.2&nbsp;s | 114,801<br>8.7&nbsp;s | 3.8&nbsp;s | 106,067<br>9.5&nbsp;s | 1,660&nbsp;MB |
| SQL Server to<br>PostgreSQL | 56,253<br>17.8&nbsp;s | 53,891<br>18.6&nbsp;s | 50,033<br>20.0&nbsp;s | 1.0&nbsp;s | 46,281<br>21.8&nbsp;s | 227&nbsp;MB |
| SQL Server to<br>SQL Server | 33,482<br>29.9&nbsp;s | 29,330<br>34.1&nbsp;s | 37,165<br>26.9&nbsp;s | 2.2&nbsp;s | 31,142<br>32.4&nbsp;s | 257&nbsp;MB |
| SQL Server to<br>a Delta table | 56,769<br>17.6&nbsp;s | 68,203<br>14.7&nbsp;s | 56,515<br>17.7&nbsp;s | 3.6&nbsp;s | 56,183<br>18.0&nbsp;s | 1,638&nbsp;MB |
| MySQL to<br>PostgreSQL | 52,897<br>18.9&nbsp;s | 56,406<br>17.7&nbsp;s | 44,649<br>22.4&nbsp;s | 1.6&nbsp;s | 53,603<br>18.8&nbsp;s | 219&nbsp;MB |
| MySQL to<br>SQL Server | 33,898<br>29.5&nbsp;s | 29,126<br>34.3&nbsp;s | 33,409<br>29.9&nbsp;s | 3.1&nbsp;s | 26,849<br>37.6&nbsp;s | 255&nbsp;MB |
| MySQL to<br>a Delta table | 59,819<br>16.7&nbsp;s | 62,459<br>16.0&nbsp;s | 50,838<br>19.7&nbsp;s | 4.9&nbsp;s | 58,008<br>17.4&nbsp;s | 1,669&nbsp;MB |
| Parquet files to<br>PostgreSQL | 73,979<br>13.5&nbsp;s | 86,272<br>11.6&nbsp;s | 84,335<br>11.9&nbsp;s | 0.4&nbsp;s | 82,345<br>12.3&nbsp;s | 375&nbsp;MB |
| Parquet files to<br>SQL Server | 28,848<br>34.7&nbsp;s | 24,154<br>41.4&nbsp;s | 32,751<br>30.5&nbsp;s | 2.6&nbsp;s | 23,059<br>43.8&nbsp;s | 396&nbsp;MB |
| Parquet files to<br>a Delta table | 102,704<br>9.7&nbsp;s | 123,379<br>8.1&nbsp;s | 102,726<br>9.7&nbsp;s | 0.3&nbsp;s | 127,454<br>7.9&nbsp;s | 1,811&nbsp;MB |

In these full loads, reading the source and staging its rows took between 48% and 86% of the time, and the merge took the rest. The result file the script writes has both times for every run.

Writing a Delta table held 1.6 to 1.8 GB at its peak, more than four times what the other destinations took.

### Change reads, 1,000,000 rows

| Source and<br>destination | Change read,<br>first run | Change read,<br>2% changed |
|---|---:|---:|
| SQL Server to<br>PostgreSQL | 34,533<br>29.0&nbsp;s | 2.1&nbsp;s |
| SQL Server to<br>SQL Server | 24,979<br>40.0&nbsp;s | 3.2&nbsp;s |
| SQL Server to<br>a Delta table | 42,994<br>23.3&nbsp;s | 4.9&nbsp;s |
| MySQL to<br>PostgreSQL | 38,313<br>26.1&nbsp;s | 3.2&nbsp;s |
| MySQL to<br>SQL Server | 24,394<br>41.0&nbsp;s | 4.5&nbsp;s |
| MySQL to<br>a Delta table | 52,596<br>19.0&nbsp;s | 6.5&nbsp;s |

A change read's first run reads the whole table, as a full load does, and its rows go to the destination in batches as a full load's do. It took from the same time as a full load into an empty table, measured beside it, to 7 seconds more: the most into SQL Server, where the merge of a change read does more work than a full load's. After that a run reads only what changed.

### 10,000,000 rows

| Source and<br>destination | Full load,<br>empty table | Full load,<br>nothing changed | Incremental,<br>first run | Incremental,<br>2% changed | Full load,<br>2% changed | Peak<br>memory |
|---|---:|---:|---:|---:|---:|---:|
| PostgreSQL to<br>PostgreSQL | 90,208<br>110.9&nbsp;s | 96,166<br>104.0&nbsp;s | 90,565<br>110.4&nbsp;s | 8.0&nbsp;s | 87,665<br>115.2&nbsp;s | 372&nbsp;MB |
| PostgreSQL to<br>SQL Server | 45,596<br>219.3&nbsp;s | 34,025<br>293.9&nbsp;s | 46,235<br>216.3&nbsp;s | 13.8&nbsp;s | 36,309<br>278.2&nbsp;s | 431&nbsp;MB |
| SQL Server to<br>PostgreSQL | 54,666<br>182.9&nbsp;s | 59,335<br>168.5&nbsp;s | 58,691<br>170.4&nbsp;s | 8.2&nbsp;s | 62,091<br>162.7&nbsp;s | 221&nbsp;MB |

## The machine and versions

The table of 1,000,000 rows was measured on 2026-12-13 at commit `5d969d4`, and the change reads on the same day at commit `5bf5092`. Both used Python 3.12.3, with one benchmark after another on one machine.

The table of 10,000,000 rows was measured on 2026-12-05 at commit `e7e385b`. Its two rows with SQL Server were measured on 2026-12-10, on machines of the same kind.

The machine and the software:

- One virtual machine: 4 cores of an Intel Xeon at 2.3 GHz, 16 GB of memory, Linux 6.18.
- The script, the source server and the destination server all ran on that machine and shared its cores and its disk. Each server ran in a Docker container with its image's default settings, and nothing tuned: only what a change read needs was turned on.
- PostgreSQL 16.16 (`postgres:16-alpine`), SQL Server 2022 CU28 (`mcr.microsoft.com/mssql/server:2022-latest`), MySQL 8.4.13 (`mysql:8.4`).
- Parquet files and Delta tables were in Azurite 3.37.0, Microsoft's emulator of Azure Blob Storage, on the same machine, with pyarrow 26.0.1 and deltalake 1.7.0.
- Ferryman's settings were its defaults, with a batch of 20,000 rows.

What this leaves out matters as much as the numbers:

- **No network.** Every connection was on one machine. Against a server in another network, round trips and bandwidth decide more of the time than anything measured here.
- **Shared cores.** Ferryman and both databases competed for four cores. On servers of their own, each has more.
- **One run at a time.** A deployment with several workers runs several pipelines at once. These are the times of one.
- **One table shape.** Wider rows, large text or binary values, and tables with many indexes on the destination all load slower by the row.
- **An emulator, not a storage account.** Files and Delta tables were read and written on the same machine. A real account adds the network and its own limits.
- **Not measured:** PostgreSQL's change data capture, a Delta table's change feed, CSV and JSON files, Amazon S3, Cosmos DB and the Snowflake destination.

## Run it yourself

You need the repository, [uv](https://docs.astral.sh/uv/) and Docker. A SQL Server source or destination also needs Microsoft's ODBC Driver 18 on the machine.

```bash
cd engine
uv sync --all-extras
uv run python scripts/benchmark.py --source postgres --destination postgres --rows 1000000
```

`--source` is `postgres`, `sqlserver`, `mysql` or `parquet` (a folder of Parquet files in Azure Blob Storage), and `--destination` is `postgres`, `sqlserver` or `delta` (a Delta table in Azure Blob Storage). `--rows` defaults to one million. `--no-change-read` leaves the two change reads out. `--output results.json` also writes everything it measured to a file: every run's times and counts, the check's counts, the machine and the servers' versions.

The script starts a container for each side (Azurite for files and Delta tables), makes the table, runs the loads, compares, prints its results and removes the containers. On the machine above, one million rows from PostgreSQL to PostgreSQL took about two minutes in all and ten million about eighteen. Ten million rows need several gigabytes of free disk, for the source table and two copies of it.

### On servers of your own

To measure your own servers, with your network between them, give the script their connection settings in place of a container:

```bash
uv run python scripts/benchmark.py --source postgres --destination sqlserver \
  --source-settings source.json --destination-settings destination.json
```

Each file holds the settings its connection takes in Ferryman, the ones [Connectors](./connectors.md) lists. For PostgreSQL:

```json
{ "host": "db.example.com", "port": 5432, "dbname": "analytics", "user": "ferryman", "password": "…", "sslmode": "require" }
```

The script works only in a namespace of its own on each side: the schema `ferryman_bench_src` on the source (on MySQL, a database of that name) and the schema `ferryman_bench_dst` on the destination. It creates a namespace that is missing, so the user needs the right to create them.

Each time the script runs, it drops its own four tables there (`orders`, `orders_full`, `orders_incremental` and `orders_changes`). It drops nothing that depends on them, so a view of yours over one of them stops the script. If either namespace holds any other table, the script stops before it runs anything. It touches nothing else.

Don't point it at a server where those names hold something of yours.

For Parquet files or a Delta table, the file holds a Blob Storage connection's settings, with a SAS token that can read, write, list and delete:

```json
{ "account": "mystorageaccount", "container": "ferryman-bench", "sas_token": "…" }
```

A container has no namespaces, so the script needs a container of its own. Each time it runs, it deletes the files in its four folders (`orders/`, `orders_full/`, `orders_incremental/` and `orders_changes/`). If the container holds any file outside those folders, the script stops before it runs anything.

A change read needs its source set up for it, and the script does that only in its own containers. On a server of yours, first do what [Connectors](./connectors.md) lists for SQL Server's change tracking or MySQL's binary log, or pass `--no-change-read`.
