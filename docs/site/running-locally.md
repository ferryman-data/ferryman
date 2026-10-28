# Running locally

## Everything in Docker (quickest)

You need Docker with Compose.

```bash
docker compose up --build
```

| What | Where |
|---|---|
| Web UI | http://localhost:5180 |
| API | http://localhost:8008 |
| Control-plane database | `localhost:55432` (`postgres` / `pg`, database `dataroute`) |
| SQL Server | `localhost:11433` |

Sign in with `admin@dataroute.dev` / `password123`, or `member@dataroute.dev` / `member123` to see what a member sees.

**A Postgres to read and write.** A second database, `demo-db`, is seeded with three tables in `src` (`demo_customers`, `demo_orders` and `demo_products`) so you can build pipelines right away. Create a connection with host `demo-db`, port `5432`, database `demo`, user `postgres`, password `demo`, and use schema `src` for a source or `dst` for a destination.

**A SQL Server to read.** `mssql` runs the AdventureWorks2022 sample database, which has several schemas. Its first start downloads the backup from GitHub into a volume and restores it, so it needs network access and takes a while; the image is `linux/amd64` (emulated on Apple Silicon). Create a SQL Server / Azure SQL connection with server `mssql`, port `1433`, database `AdventureWorks2022`, user `dataroute_reader`, password `Reader_dev1!`, and trust the server certificate. That login is read-only.

The compose file is for development only: its secret key and passwords are public. It sets `DATAROUTE_ALLOW_CONTROL_PLANE_DESTINATION=true`, so a **destination** may write into DataRoute's own database `db` (never into the schema holding DataRoute's tables); delete that line to restore the default, where it is refused. Reading from `db` is always refused.

## Apps on your machine, database in Docker

Use this for day-to-day development. You need:

- Python 3.12 (pinned in `engine/.python-version`) and [uv](https://docs.astral.sh/uv/). Use `uv`, not `pip`.
- Node 22.
- Docker, for the control-plane database and for most connector tests.

Start the database and set the environment. The key is a Fernet key for the encrypted secrets; generate your own:

```bash
docker compose up -d db

cd engine
uv sync

export DATAROUTE_DB_URL=postgresql://postgres:pg@localhost:55432/dataroute
export DATAROUTE_SECRET_KEY=$(uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
export DATAROUTE_API_SESSION_SECRET=any-private-random-string
export DATAROUTE_API_SESSION_HTTPS_ONLY=false   # plain http locally
```

Create the schema and the first users. The seed script has no default credentials and exits unless all four variables are set:

```bash
uv run alembic upgrade head

DATAROUTE_SEED_EMAIL=admin@example.com DATAROUTE_SEED_PASSWORD=change-me \
DATAROUTE_SEED_MEMBER_EMAIL=member@example.com DATAROUTE_SEED_MEMBER_PASSWORD=change-me-too \
  uv run python scripts/seed.py
```

Run the three engine processes, each in its own terminal with the same environment. Each serves `/metrics` (and the scheduler and worker their health probes) on `DATAROUTE_OPS_PORT`, so on one machine each needs its own, or the second fails with "Address already in use":

```bash
DATAROUTE_OPS_PORT=9112 uv run dataroute-api      # :8000, metrics on :9112
uv run dataroute-scheduler                        # probes and metrics on :9110
DATAROUTE_OPS_PORT=9111 uv run dataroute-worker   # probes and metrics on :9111
```

Run the UI:

```bash
cd web
npm ci
npm run dev                  # http://localhost:5173
```

The dev server proxies `/api` to `http://localhost:8000` and strips the prefix, so the browser sees one origin and session cookies work without CORS. Set `VITE_API_TARGET` to point it elsewhere.

To build a pipeline you also need databases to read from and write to. `demo-db` is not published to your machine, so point connections at your own Postgres instances, or use the full Docker stack above.

The SQL Server connector needs `pyodbc` and a system ODBC driver, which a plain `uv sync` does not install. Add `--extra azuresql` and the Microsoft driver to use it locally; the Docker images have both. AWS cloud credentials need botocore: add `--extra aws` (the API and worker images have it). Reading Parquet or Delta tables from Blob Storage needs pyarrow and deltalake: add `--extra azureblob` (the API and worker images have them, and the dev dependencies include them for the tests).
