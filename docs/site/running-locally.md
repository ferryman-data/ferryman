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
| Control-plane database | `localhost:55432` (`postgres` / `pg`, database `ferryman`) |
| SQL Server | `localhost:11433` |

Sign in with `admin@ferryman.dev` / `password123`. To see what a member sees, sign in with `member@ferryman.dev` / `member123`.

**A Postgres to read and write.** A second database, `demo-db`, is seeded with three tables in `src` (`demo_customers`, `demo_orders` and `demo_products`), so you can build pipelines right away. Create a connection with host `demo-db`, port `5432`, database `demo`, user `postgres` and password `demo`. Use schema `src` for a source or `dst` for a destination.

**A SQL Server to read.** `mssql` runs the AdventureWorks2022 sample database, which has several schemas. Its first start downloads the backup from GitHub into a volume and restores it, so it needs network access and takes a while. The image is `linux/amd64` (emulated on Apple Silicon). Create a SQL Server / Azure SQL connection with server `mssql`, port `1433`, database `AdventureWorks2022`, user `ferryman_reader` and password `Reader_dev1!`, and trust the server certificate. That login is read-only.

The compose file is for development only, because its secret key and passwords are public. Ferryman refuses to start with that key or session secret anywhere else: the file sets `FERRYMAN_ALLOW_PUBLISHED_SECRETS=true` to let them through, and each process logs a warning that it is on. Never copy that line into a deployment.

Its ports are published on `127.0.0.1` only, so you can reach the stack from this machine but not from the rest of your network. To reach it from another machine, change the passwords first, then change a port's `127.0.0.1:` prefix in `docker-compose.yml`.

The file sets `FERRYMAN_ALLOW_CONTROL_PLANE_DESTINATION=true`, so a **destination** may write into Ferryman's own database `db` (but never into the schema that holds Ferryman's tables). Delete that line to go back to the default, where Ferryman refuses that destination. Ferryman always refuses to read from `db`.

**A volume from before the rename to Ferryman.** The control-plane database used to be named `dataroute`. Postgres names the database only when its volume is first created, so on an older `pgdata` volume `migrate` fails with `database "ferryman" does not exist`. You can start over with `docker compose down -v`, which deletes the local data. Or you can rename the database before you start the rest:

```bash
docker compose up -d db
```

```bash
docker compose exec db psql -U postgres -c 'ALTER DATABASE dataroute RENAME TO ferryman'
```

That volume keeps its `@dataroute.dev` users, and the seed adds the `@ferryman.dev` ones beside them.

## Apps on your machine, database in Docker

Use this for day-to-day development. You need:

- Python 3.12 (pinned in `engine/.python-version`) and [uv](https://docs.astral.sh/uv/). Use `uv`, not `pip`.
- Node 22.
- Docker, for the control-plane database and for most connector tests.

Start the database and set the environment. The key is a Fernet key that encrypts the stored secrets. Generate your own:

```bash
docker compose up -d db

cd engine
uv sync

export FERRYMAN_DB_URL=postgresql://postgres:pg@localhost:55432/ferryman
export FERRYMAN_SECRET_KEY=$(uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
export FERRYMAN_API_SESSION_SECRET=any-private-random-string
export FERRYMAN_API_SESSION_HTTPS_ONLY=false   # plain http locally
```

Create the schema and the first users. The seed script has no default credentials, and it exits unless you set the admin's email and password. The member's two variables are optional: leave both out to create the admin alone.

```bash
uv run alembic upgrade head

FERRYMAN_SEED_EMAIL=admin@example.com FERRYMAN_SEED_PASSWORD=change-me \
FERRYMAN_SEED_MEMBER_EMAIL=member@example.com FERRYMAN_SEED_MEMBER_PASSWORD=change-me-too \
  uv run python scripts/seed.py
```

Run the three engine processes, each in its own terminal with the same environment. Each one serves `/metrics` on `FERRYMAN_OPS_PORT`, and the scheduler and worker serve their health probes there too. On one machine, give each process its own port, or the second one fails with "Address already in use":

```bash
FERRYMAN_OPS_PORT=9112 uv run ferryman-api     # :8000, metrics on :9112
uv run ferryman-scheduler                       # probes and metrics on :9110
FERRYMAN_OPS_PORT=9111 uv run ferryman-worker   # probes and metrics on :9111
```

Run the UI:

```bash
cd web
npm ci
npm run dev                  # http://localhost:5173
```

The dev server proxies `/api` to `http://localhost:8000` and strips the prefix. The browser sees one origin, so session cookies work without CORS. Set `VITE_API_TARGET` to point the proxy elsewhere.

To build a pipeline you also need databases to read from and write to. `demo-db` is not published to your machine, so point your connections at your own Postgres instances, or use the full Docker stack above.

Some features need extra packages:

- **SQL Server** needs `pyodbc` and a system ODBC driver, which a plain `uv sync` does not install. To use it locally, add `--extra azuresql` and the Microsoft driver. The Docker images have both.
- **AWS cloud credentials** need botocore. Add `--extra aws`. The API and worker images have it.
- Reading **Parquet or Delta tables in Blob Storage** needs pyarrow and deltalake. Add `--extra azureblob`. The API and worker images have them, and the dev dependencies include them for the tests.
- **Snowflake** needs its driver. Add `--extra snowflake`. The API and worker images have it, and so do the dev dependencies.
