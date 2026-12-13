# Benchmark

This page shows how fast Ferryman copies a table, and whether the destination ends up holding what the source holds. One script in the repository makes a fixed table, copies it through Ferryman, times each run, and then compares every row and every value in the destination with the source. You can run it yourself, on containers it starts or on servers of your own.

The numbers on this page come from that script. They say how one machine did, so read them next to [the machine](#the-machine-and-versions) they were measured on.

## What it measures

Each benchmark copies one table, `orders`, from a source to a destination five times:

| Run | Pipeline | What it reads |
|---|---|---|
| Full load into an empty table | `FULL_LOAD`, `MERGE` | Every row. The destination table doesn't exist yet. |
| Full load again, nothing changed | the same | Every row again. Every one is already in the destination, so the merge writes none. |
| Incremental, first run | `INCREMENTAL` on `updated_at`, `MERGE`, into a second table | Every row, since it has no watermark yet. |
| Incremental, 2% changed | the same | Only the rows past its watermark, after 1% of the source's rows were updated and another 1% added. |
| Full load, 2% changed | the first pipeline | Every row, of which 2% are new or changed. |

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

Every value is worked out from the row's `id` by arithmetic, with nothing random, so the table is the same on every machine and on every source. A row is about 250 characters as text.

The values are chosen to catch a careless copy. A quarter of the notes are `NULL`, and so are some discounts and ship dates. Other notes are an empty text, the text `NULL`, text with quotes, commas, tabs, line breaks and backslashes, and text with a space at each end. Names and notes hold accented letters, Chinese characters and an emoji. Amounts are negative in places, discounts are floating-point numbers with 16 or 17 significant digits, and both times carry microseconds.

## The check

After the five runs, the script reads the source table and each of the two destination tables in key order and compares them row by row and value by value. It reads them with the databases' own drivers (psycopg2, pyodbc and PyMySQL), not with Ferryman's connectors, so a mistake in how Ferryman reads a value can't hide itself.

Values are compared as what they are, whatever type each database holds them in. A time with a zone is compared as an instant, a number by its value, text character for character, and `NULL` only equals `NULL`. A float must be the same float to the last bit.

The check counts rows the destination lacks, rows it has that the source doesn't, and rows with any value different. It names the first few and the columns that differ. The script exits with an error unless all three counts are zero for both tables. It also prints a fingerprint of the source's rows (a SHA-256 over them), so two people can tell that they measured the same data.

## Results

Each cell is the rows a second and, under it, the run's whole time. The incremental run that reads 2% of the table shows only its time, since most of it is the run's fixed cost. Peak memory is the most memory the script's process held during the runs.

**In every benchmark below, both destination tables matched the source: no row missing, none unexpected, none different.**

### 1,000,000 rows

| Source and<br>destination | Full load,<br>empty table | Full load,<br>nothing changed | Incremental,<br>first run | Incremental,<br>2% changed | Full load,<br>2% changed | Peak<br>memory |
|---|---:|---:|---:|---:|---:|---:|
| PostgreSQL to<br>PostgreSQL | 89,270<br>11.2&nbsp;s | 98,405<br>10.2&nbsp;s | 89,563<br>11.2&nbsp;s | 0.8&nbsp;s | 92,656<br>10.9&nbsp;s | 371&nbsp;MB |
| PostgreSQL to<br>SQL Server | 41,953<br>23.8&nbsp;s | 31,743<br>31.5&nbsp;s | 44,212<br>22.6&nbsp;s | 2.5&nbsp;s | 35,448<br>28.5&nbsp;s | 392&nbsp;MB |
| SQL Server to<br>PostgreSQL | 49,203<br>20.3&nbsp;s | 52,299<br>19.1&nbsp;s | 47,657<br>21.0&nbsp;s | 1.0&nbsp;s | 48,123<br>21.0&nbsp;s | 220&nbsp;MB |
| SQL Server to<br>SQL Server | 38,442<br>26.0&nbsp;s | 33,341<br>30.0&nbsp;s | 41,630<br>24.0&nbsp;s | 2.0&nbsp;s | 34,881<br>29.0&nbsp;s | 232&nbsp;MB |
| MySQL to<br>PostgreSQL | 67,550<br>14.8&nbsp;s | 67,611<br>14.8&nbsp;s | 63,225<br>15.8&nbsp;s | 1.2&nbsp;s | 68,489<br>14.8&nbsp;s | 217&nbsp;MB |
| MySQL to<br>SQL Server | 42,393<br>23.6&nbsp;s | 36,365<br>27.5&nbsp;s | 42,796<br>23.4&nbsp;s | 2.4&nbsp;s | 34,699<br>29.1&nbsp;s | 239&nbsp;MB |

### 10,000,000 rows

| Source and<br>destination | Full load,<br>empty table | Full load,<br>nothing changed | Incremental,<br>first run | Incremental,<br>2% changed | Full load,<br>2% changed | Peak<br>memory |
|---|---:|---:|---:|---:|---:|---:|
| PostgreSQL to<br>PostgreSQL | 90,208<br>110.9&nbsp;s | 96,166<br>104.0&nbsp;s | 90,565<br>110.4&nbsp;s | 8.0&nbsp;s | 87,665<br>115.2&nbsp;s | 372&nbsp;MB |
| PostgreSQL to<br>SQL Server | 45,596<br>219.3&nbsp;s | 34,025<br>293.9&nbsp;s | 46,235<br>216.3&nbsp;s | 13.8&nbsp;s | 36,309<br>278.2&nbsp;s | 431&nbsp;MB |
| SQL Server to<br>PostgreSQL | 54,666<br>182.9&nbsp;s | 59,335<br>168.5&nbsp;s | 58,691<br>170.4&nbsp;s | 8.2&nbsp;s | 62,091<br>162.7&nbsp;s | 221&nbsp;MB |

In these full loads, reading the source and staging its rows took between 43% and 92% of the time, and the merge took the rest. The result file the script writes has both times for every run.

## The machine and versions

Measured on 2026-12-05 at commit `e7e385b`, with Python 3.12.3, except for these rows:

- PostgreSQL to SQL Server was measured on 2026-12-10 on the same kind of machine, at commit `1e81eef`, with SQL Server 2022 CU28.
- The three rows that read from SQL Server were measured on 2026-12-10 too, on a machine of the same kind with a Xeon at 2.1 GHz and SQL Server 2022 CU28. They include the change that hands SQL Server's rows over in batches.
- The two rows that read from MySQL were measured on 2026-12-11 on a machine of the same kind. They include the change that hands MySQL's rows over in batches.

The machine and the software:

- One virtual machine: 4 cores of an Intel Xeon at 2.3 GHz, 16 GB of memory, Linux 6.18.
- The script, the source server and the destination server all ran on that machine and shared its cores and its disk. Each server ran in a Docker container with its image's default settings, with nothing tuned.
- PostgreSQL 16.16 (`postgres:16-alpine`), SQL Server 2022 CU27 (`mcr.microsoft.com/mssql/server:2022-latest`), MySQL 8.4.13 (`mysql:8.4`).
- Ferryman's settings were its defaults, with a batch of 20,000 rows.

What this leaves out matters as much as the numbers:

- **No network.** Every connection was on one machine. Against a server in another network, round trips and bandwidth decide more of the time than anything measured here.
- **Shared cores.** Ferryman and both databases competed for four cores. On servers of their own, each has more.
- **One run at a time.** A deployment with several workers runs several pipelines at once. These are the times of one.
- **One table shape.** Wider rows, large text or binary values, and tables with many indexes on the destination all load slower by the row.
- **Not measured:** change data capture, SQL Server's change tracking, files and Delta tables, Cosmos DB, and the Snowflake and Delta destinations.

## Run it yourself

You need the repository, [uv](https://docs.astral.sh/uv/) and Docker. A SQL Server source or destination also needs Microsoft's ODBC Driver 18 on the machine.

```bash
cd engine
uv sync --all-extras
uv run python scripts/benchmark.py --source postgres --destination postgres --rows 1000000
```

`--source` is `postgres`, `sqlserver` or `mysql`, and `--destination` is `postgres` or `sqlserver`. `--rows` defaults to one million. `--output results.json` also writes everything it measured to a file: every run's times and counts, the check's counts, the machine and the servers' versions.

The script starts a container for each side, makes the table, runs the five loads, compares, prints its results and removes the containers. On the machine above, one million rows from PostgreSQL to PostgreSQL took about two minutes in all and ten million about eighteen. Ten million rows need several gigabytes of free disk, for the source table and two copies of it.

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

Each time the script runs, it drops its own three tables there (`orders`, `orders_full` and `orders_incremental`). It drops nothing that depends on them, so a view of yours over one of them stops the script. If either namespace holds any other table, the script stops before it runs anything. It touches nothing else.

Don't point it at a server where those names hold something of yours.
