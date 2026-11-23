# Connections and pipelines as files

A deployment's connections and pipelines can be written out as YAML files: to read them in a pull request, to keep a record of them in a repository, or to see exactly how a pipeline is set.

The `ferryman` command does it. It is a client of the API with an [API key](./using.md#api-keys), so it sees what that key may see and nothing else.

**What it does today is write the files** (`ferryman export`). Showing what a set of files would change in a deployment, and applying them, are not built yet.

## Running the command

`ferryman` is in the API image. It reads two environment variables and takes neither as an argument:

| Variable | What it is |
|---|---|
| `FERRYMAN_URL` | The API's address. Through the web image it ends in `/api` (`https://ferryman.example.com/api`); straight to the API it does not (`http://api:8000`). |
| `FERRYMAN_API_KEY` | An API key. For `export` it needs `connections:view` and `pipelines:view` (which itself needs `runs:view`). |

```bash
mkdir -p ferryman
docker run --rm \
  --user "$(id -u):$(id -g)" \
  -e FERRYMAN_URL=https://ferryman.example.com/api \
  -e FERRYMAN_API_KEY \
  -v "$PWD/ferryman":/files \
  ghcr.io/ferryman-data/ferryman-api:<version> \
  ferryman export /files
```

- `--user` makes the files yours: the image otherwise runs as a user of its own, which cannot write to your directory. Make the directory first, as above: one Docker makes for you belongs to root.
- `-e FERRYMAN_API_KEY` with no value passes the variable from your shell, so the key is never in the command.
- Use the image of the version the deployment runs: the command knows that version's connectors and settings.

It exits `0` when it is done and `1` when it is not, with the reason on standard error. `ferryman --help` lists the commands.

## Export

`ferryman export <directory>` writes one file for each connection and each pipeline:

```
connections/warehouse.yaml
connections/crm.yaml
pipelines/orders.yaml
```

- A file is named for its object: `orders.yaml` for `orders`. A name that is not lowercase letters, digits, `.`, `_` and `-` (`Orders EU`) has what cannot be in a file name made `-` and a mark of its own on the end (`Orders-EU-3f9a01c2d47b55e0.yaml`), and so does a name that itself ends like such a mark or that Windows keeps for a device (`con`, `nul`), so an object's file is the same whichever others exist.
- It writes only into an empty directory, or one that does not exist yet, which it makes. `--force` writes into a directory that has files: it writes each object over its own file and leaves every other file, that of an object deleted or renamed since included: remove those yourself.
- It prints each file it wrote and then the secrets the files name.
- A connection the key may not use is still written, as the API shows it.
- It changes nothing in the deployment.

## The files

Each file holds one document. A file may hold several, separated by `---`, and files may be in any directories under the one you name, hidden ones excepted. Only `true` and `false` are booleans (a column may be named `no`), a key is written once in a mapping, and YAML's merge key (`<<`) is not read.

```yaml
apiVersion: ferryman/v1
kind: Connection
name: warehouse
spec:
  roles:
  - destination
  connector: postgres
  config:
    host: db.internal
    port: 5432
    dbname: analytics
    user: loader
    password:
      env: WAREHOUSE__PASSWORD
  max_concurrent_runs: 4
```

```yaml
apiVersion: ferryman/v1
kind: Pipeline
name: orders
spec:
  source: crm
  destination: warehouse
  stream: orders
  read_strategy: INCREMENTAL
  write_mode: MERGE
  delete_strategy: IGNORE
  primary_key_columns:
  - id
  read_config:
    namespace: public
    cursor_column: updated_at
  schedule_type: SLA_DRIVEN
  schedule_config:
    sla_seconds: 3600
    min_interval_seconds: 300
```

`spec` is what the API takes to create the object (`POST /api/connections`, `POST /api/pipelines`; the API's own reference is at `/api/docs`), with names where the API takes ids:

- **A pipeline's `source` and `destination`** are connections' names.
- **A connection's `cloud_credential`** is a [cloud credential](./cloud-sign-in.md)'s name.
- **A connection's `access_roles`** are roles' names. Left out, everyone who may use connections may use it; an empty list is admins only.
- **A secret** is never in a file. Where a connection has one (a password, a key, a token), the file names an environment variable instead: `password: { env: WAREHOUSE__PASSWORD }`. Export names it for the connection and the setting, with two underscores between them: `WAREHOUSE__PASSWORD` for the password of `warehouse`. A connection whose name is not lowercase words joined by single underscores (`Warehouse EU`) gets a mark of its own on the end instead (`WAREHOUSE_EU_PASSWORD_3F9A01C2D47B55E0`): two such names can give the same variable, and a variable must never pass from one connection to another, whichever of them exist. Rename a variable as you like.

What a file leaves out:

- **A setting left at its default.** A pipeline's retries, its answer to a type change and its lineage columns are written only when they were changed. A connection's `config` is written whole.
- **`status`.** It is written, beside `name`, only for an object that is paused or disabled (`status: PAUSED`).
- **Anything the deployment made itself:** ids, runs, when something last happened, who accepted a loss of data. A pipeline's accepted losses are written as `acknowledged_data_loss`, the list alone.

A name is how a file's object is told from another: a kind has each name once.
