# Connections and pipelines as files

A deployment's connections and pipelines can be written out as YAML files: to read them in a pull request, to keep a record of them in a repository, or to see exactly how a pipeline is set.

The `ferryman` command does it. It is a client of the API with an [API key](./using.md#api-keys), so it sees what that key may see and nothing else.

It writes the files (`ferryman export`), says what a set of files would change in a deployment (`ferryman plan`), and makes the deployment as the files have it (`ferryman apply`). The first two change nothing.

## Running the command

`ferryman` is in the API image. It reads two environment variables and takes neither as an argument:

| Variable | What it is |
|---|---|
| `FERRYMAN_URL` | The API's address. Through the web image it ends in `/api` (`https://ferryman.example.com/api`); straight to the API it does not (`http://api:8000`). |
| `FERRYMAN_API_KEY` | An API key. `export` and `plan` need `connections:view` and `pipelines:view` (which itself needs `runs:view`); for what more `plan` and `apply` need, see [what the key needs](#what-the-key-needs). |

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

`ferryman --help` lists the commands. A command exits `0` when it is done and `1` when it is not. What stops a command altogether is said on standard error; what `apply` did and did not do, object by object, is on standard output; `plan` also exits `2`, for a plan with changes. A secret a file names is read from the environment of the command, so pass each with `-e NAME` as the key is passed.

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

## Plan

`ferryman plan <directory>` reads the files and the deployment and says what applying the files would do, one line for each object that would change, with what differs under it:

```
update     Connection crm
    config.host: "db.internal" -> "db2.internal"
    secret password: sent from CRM__PASSWORD (set)
    restarts orders from the beginning
update     Pipeline orders
    max_retries: 3 -> 5
unmanaged  Pipeline scratch
Plan: 0 to create, 2 to update, 0 to replace, 0 to rename, 0 to change status; 14 unchanged, 1 unmanaged.
```

| Line | What it means |
|---|---|
| `create` | The files have it and the deployment does not. |
| `update` | Both have it and a setting differs. Each is listed, as it is and as the file has it. |
| `replace` | A pipeline whose connections, table, target or the fixed part of how it reads differ. Those cannot be edited: it would be deleted and made again, and start from the beginning. |
| `rename` | Only its name differs. A document says what it was called with `previously: <old name>`, beside `name`; without it a new name is a new object, and the old one is unmanaged. |
| `status` | Only its status differs. A document with no `status` leaves the object's as it is. |
| `unmanaged` | The deployment has it and no file does. It is left alone. |
| `unchanged` | Counted, and listed with `--verbose`. |

It changes nothing, and asks the server two things without saving:

- **What a connection's change would restart.** A change to where a connection points restarts its pipelines from the beginning, and the plan names each. The API wants the connection's secrets again whenever another of its settings changes, so `plan` reads their variables for this; with one unset it says the restarts were not checked.
- **Whether a pipeline passes pre-flight,** the check the wizard makes, for which the server connects to the source and the destination: a new pipeline, a replaced one, and one whose way of reading or writing changes. An edit of a schedule, a retry or a time limit is saved without a look at either database: its settings alone are asked about, and nothing connects. An edit keeps the schema and the file settings a pipeline reads with when its document leaves them out, and is pre-flighted with them. What pre-flight refuses is an error in the plan. A pipeline on a connection the same files create or point elsewhere is not pre-flighted, since the check would be of a connection that is not there yet, or of the old one; nor is any edit on a disabled connection, where pre-flight answers only that nothing can be created.

**Secrets.** A plan never shows a secret's value: it says which variable a secret will be sent from and whether that variable is set. A connection's stored secret is kept, and its variable not read, unless the connection is new or one of its settings changes. Its roles, who may use it and its limit on runs are not settings in that sense. A secret the document no longer names is removed from the connection.

**Data loss.** Where pre-flight finds that the destination would hold less than the source has (a time's digits cut, a number rounded), a new pipeline is an error until its document accepts exactly those losses as `acknowledged_data_loss`; the plan prints the list to write. For a pipeline that exists, only what a run found can be accepted: the plan says when its last run found a loss nobody has accepted, and writing that list in its document accepts it. A loss pre-flight finds for an edit is said and stops nothing, since the edit is saved either way and the next run records it. An acceptance is not withdrawn by leaving it out.

**Exit codes.** `0`: nothing would change. `2`: something would. `1`: the plan has an error, or with `--strict`, something could not be checked or a secret it would send has no variable set. `--json` prints the plan as one JSON document, for a CI step to read.

## Apply

`ferryman apply <directory>` prints the plan and then carries it out. At a terminal it asks once before it starts; anywhere else it needs `--yes`.

```
update     Pipeline orders
    max_retries: 3 -> 5
create     Connection lake
    secret password: sent from LAKE__PASSWORD (set)
Plan: 1 to create, 1 to update, 0 to replace, 0 to rename, 0 to change status; 14 unchanged, 0 unmanaged.

created    Connection lake
updated    Pipeline orders
Applied: 2 done.
```

A plan with an error in it is not applied at all. Otherwise each change is its own request to the API, as in the app, in this order: connections, then pipelines, then statuses, then what `--prune` deletes.

- **A connection is checked before it is saved,** as the app checks it: that it connects, and what its credentials may do. A check that fails stops that connection; what could not be checked, and a warning, are printed under it and stop nothing. The check is limited to a number a minute for a key, and `apply` waits when it is told to. It waits in one other place: to pause or disable a pipeline it has just made.
- **A secret** is read from its variable when it is sent: for a new connection, for one whose settings change, and for every connection with `--rotate-secrets`. A variable that is not set fails that connection, before anything is sent.
- **Pipelines are planned again once the connections are done,** so one on a connection the files just made is pre-flighted then.
- **A status** is set last: a connection the files pause or disable has its pipelines made first. One that is disabled, and that the files make active or paused, is first made paused, since nothing is made on a disabled connection; paused, it takes new pipelines and still runs none. It is made active only at the end, once its pipelines are as the files have them, and not at all while one of them failed to change. What the files stop is stopped before anything is made active. A new pipeline whose document pauses or disables it is set so as it is made. Where the API takes two steps (from disabled to paused: enabled, then paused) and the second fails, the outcome says where the object was left. A connection the files disable is paused instead while a pipeline of the files is still to be made on it, since a disabled connection takes none: the next `apply` makes the pipeline and disables it.
- **One failure does not stop the rest.** A pipeline whose connection failed is skipped and said so; everything else is carried out. Run `apply` again to finish what is left: what was done plans as unchanged (`--rotate-secrets` sends every secret again each time it is given).
- **Each outcome is printed as it happens,** with what the API warned of under it (a replication slot or a staging table it could not clean up). Interrupted, or unable to read the deployment again part-way, it says so: what is listed was done.
- **It is not one transaction.** What was done before a failure stays done.

It exits `0` when everything was done and `1` when anything failed, was skipped or was refused. `--json` prints the plan and what was done as one JSON document; it never asks, so it needs `--yes`.

What it does only when told to:

| Flag | Without it | With it |
|---|---|---|
| `--allow-restarts` | A connection's change that would restart pipelines is refused, naming them. | It is saved, restarting exactly the pipelines the plan named. If the server would restart any other, it refuses. |
| `--replace` | A pipeline to be replaced is refused. | It is deleted and made again. Its table in the destination is kept, and it starts from the beginning. One that is paused or disabled is replaced only if its document says its status (`status: PAUSED`), and is set so as it is made: made again it would otherwise be active. One whose pre-flight could not be checked is not deleted: whether it could be made again is not known. It is pre-flighted once more just before its delete, and only a pipeline the plan showed as replaced is: one made anew under its name since is left alone. |
| `--prune` | What is unmanaged is left alone. | Unmanaged pipelines are deleted, then unmanaged connections that no pipeline in the files uses: only those the plan showed, never one made while it ran. No table is ever dropped. |
| `--rotate-secrets` | A stored secret is kept. | Every connection's secrets are sent again from their variables. |

Accepting a loss of data is never a flag: it is the `acknowledged_data_loss` list in the pipeline's document, as [the plan](#plan) says.

### What the key needs

| To | The key needs |
|---|---|
| See the differences | `connections:view`, `pipelines:view` |
| Ask what a connection's change would restart | `connections:update`, and `pipelines:update` when it would restart any |
| Pre-flight a pipeline, or ask about an edit's settings | `connections:use`, `pipelines:create` |
| Make, change or delete a connection | `connections:create`, `connections:update`, `connections:delete` |
| Make, change or delete a pipeline | `pipelines:create` and `connections:use`, `pipelines:update`, `pipelines:delete` |
| Pause, resume, disable or enable | `connections:update` for a connection, `pipelines:operate` for a pipeline |

A key without what a check needs still gets every difference, with a line saying what was not checked. What a key may not ask about, it may not do either.

**Restricted connections.** A key may use a connection restricted to some roles only if it lists that connection, which is chosen when the key is made, or if the key itself made or restricted it: a connection `apply` creates with `access_roles` is the key's to go on using. A [cloud credential](./cloud-sign-in.md) must be one open to every role that can create connections, since a key can be given no other.

## From staging to production

The same files make the same connections and pipelines in another deployment, given that deployment's secrets. A way to work:

1. **Export staging once,** into a repository:

   ```bash
   mkdir -p ferryman
   docker run --rm --user "$(id -u):$(id -g)" \
     -e FERRYMAN_URL=https://staging.example.com/api -e FERRYMAN_API_KEY \
     -v "$PWD/ferryman":/files ghcr.io/ferryman-data/ferryman-api:<version> \
     ferryman export /files
   ```

   Read what it wrote. A setting that differs between the two deployments (a host, a database) is a line to change before production reads it, or a reason for a directory for each.

2. **Change the files in a pull request,** and have CI plan them against staging. `plan` exits `2` when something would change, so a step that only reports treats `2` as success, and `--strict` makes it fail when a check could not be made:

   ```bash
   docker run --rm -e FERRYMAN_URL -e FERRYMAN_API_KEY -e CRM__PASSWORD \
     -v "$PWD/ferryman":/files:ro ghcr.io/ferryman-data/ferryman-api:<version> \
     ferryman plan --strict /files || [ $? -eq 2 ]
   ```

3. **Apply to staging when it is merged,** with `--yes`, and each secret the files name passed from the CI system's own secrets:

   ```bash
   docker run --rm -e FERRYMAN_URL -e FERRYMAN_API_KEY -e CRM__PASSWORD -e WAREHOUSE__PASSWORD \
     -v "$PWD/ferryman":/files:ro ghcr.io/ferryman-data/ferryman-api:<version> \
     ferryman apply --yes /files
   ```

4. **Apply the same files to production,** with production's address, key and secrets. The first time, every object is a `create`; after that, only what changed.

What to decide for your own pipeline:

- **Which flags CI may pass.** Without `--allow-restarts`, `--replace` and `--prune`, CI can only add and edit. A change that needs one of them fails with a line saying which, for a person to run.
- **Whether the files hold the whole deployment.** What no file has is `unmanaged` and left alone, so files and the app can be used side by side. With `--prune` the files are the whole of it.
- **What the key may do.** A key for `plan` needs less than a key for `apply` ([what the key needs](#what-the-key-needs)); a key limited to the CI system's addresses can be used from nowhere else ([API keys](./using.md#api-keys)).
- **Statuses.** A document with no `status` leaves the object's as it is, so pausing a pipeline in the app is not undone by the next apply. Write `status` where the files should decide it.

A change made in the app shows in the next `plan` as a difference, and the next `apply` sets it back to what the files say.

## The files

Each file holds one document. A file may hold several, separated by `---`, and files may be in any directories under the one you name, hidden ones excepted. Only `true` and `false` are booleans (a column may be named `no`), a date is the text it was written as, a key is written once in a mapping, and YAML's merge key (`<<`) is not read.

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
