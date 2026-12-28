# Connections and pipelines as files

You can write a deployment's connections and pipelines out as YAML files. That lets you read them in a pull request, keep a record of them in a repository, or see exactly how a pipeline is set.

The `ferryman` command does this. It is a client of the API and uses an [API key](./using.md#api-keys), so it sees only what that key may see.

It has three commands:

- `ferryman export` writes the files.
- `ferryman plan` shows what a set of files would change in a deployment.
- `ferryman apply` makes the deployment match the files.

`export` and `plan` change nothing.

## Running the command

`ferryman` is in the API image. It reads two environment variables, and you can't pass either as an argument:

| Variable | What it is |
|---|---|
| `FERRYMAN_URL` | The API's address. Through the web image it ends in `/api` (`https://ferryman.example.com/api`). Straight to the API it does not (`http://api:8000`). |
| `FERRYMAN_API_KEY` | An API key. `export` and `plan` need `connections:view` and `pipelines:view` (which itself needs `runs:view`). For what else `plan` and `apply` need, see [what the key needs](#what-the-key-needs). |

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

- `--user` makes the files yours. Without it, the image runs as a user of its own, which can't write to your directory. Create the directory first, as above, because a directory Docker creates for you belongs to root.
- `-e FERRYMAN_API_KEY` with no value passes the variable from your shell, so the key never appears in the command.
- Use the image of the version the deployment runs. The command knows that version's connectors and settings.

`ferryman --help` lists the commands.

- **Exit codes.** A command exits `0` when it finished its work and `1` when it did not. `plan` also exits `2` when the plan has changes.
- **Output.** If a command can't run at all, it prints the reason to standard error. `apply` prints what it did and did not do, object by object, to standard output.
- **Secrets.** The command reads each secret that a file names from its own environment, so pass each one with `-e NAME`, the same way you pass the key.

## Export

`ferryman export <directory>` writes one file for each connection and each pipeline:

```
connections/warehouse.yaml
connections/crm.yaml
pipelines/orders.yaml
```

Export changes nothing in the deployment. It prints each file it wrote, and then the secrets that the files name. It also writes the connections that the key may not use, with the settings the API shows for them.

**File names.** A file is named after its object, so `orders` is written to `orders.yaml`.

- If a name contains anything other than lowercase letters, digits, `.`, `_` and `-` (`Orders EU`), export replaces each character that can't be in a file name with `-` and appends a 16-character hash of the name (`Orders-EU-3f9a01c2d47b55e0.yaml`).
- Export does the same for a name that itself ends like such a hash, and for a name that Windows reserves for a device (`con`, `nul`).
- Because of this, an object's file name is the same no matter which other objects exist.

**Where it writes.** Export writes only into an empty directory, or into a directory that does not exist yet, which it creates.

- With `--force`, export writes into a directory that already has files. It overwrites each object's own file and leaves every other file alone.
- The files it leaves alone include the file of an object that has since been deleted or renamed. Remove those files yourself.

## Plan

`ferryman plan <directory>` reads the files and the deployment and shows what applying the files would do. Run it before `apply`, or in CI on a pull request. It prints one line for each object that would change, with the differences under it:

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
| `update` | Both have it and a setting differs. The plan lists each setting, as it is now and as the file has it. |
| `replace` | A pipeline differs in a setting that can't be edited, so it would be deleted, created again, and would start from the beginning. See the list below. |
| `rename` | Only its name differs. The document gives the old name as `previously: <old name>`, beside `name`. Without `previously`, the new name is a new object and the old one is unmanaged. A new pipeline can't write the table of an unmanaged one: the plan has an error that says so. To put it in the unmanaged pipeline's place, name that pipeline in `previously` and pass `--replace`. |
| `status` | Only its status differs. A document with no `status` leaves the object's status as it is. |
| `unmanaged` | The deployment has it and no file does. It is left alone. |
| `unchanged` | Counted, and listed with `--verbose`. |

A pipeline is a `replace` when any of these differ:

- its connections;
- its table;
- its target, apart from a target setting that an edit may change, such as SQL Server's lock;
- the fixed part of how it reads.

### What plan checks on the server

`plan` changes nothing. It asks the server two things without saving anything.

**What a connection's change would restart.** Changing where a connection points restarts its pipelines from the beginning, and the plan names each one. The API asks for the connection's secrets again whenever another of its settings changes, so `plan` reads the secrets' variables for this check. If one of them is unset, the plan says that the restarts were not checked.

**Whether a pipeline passes pre-flight.** Pre-flight is the check the wizard makes, and the server connects to the source and the destination for it. `plan` pre-flights a new pipeline, a replaced pipeline, and a pipeline whose way of reading or writing changes. Anything that pre-flight refuses is an error in the plan.

- **Edits that need no database.** An edit of a schedule, a retry or a time limit is saved without a look at either database. For such an edit, `plan` asks the server to check only the settings, and the server connects to neither database.
- **Settings the document leaves out.** If you edit a pipeline and its document leaves out the schema it reads from (`read_config.namespace`) or its file settings (`read_config.options`), the pipeline keeps the stored value, and pre-flight checks the edit with that value.
- **File settings the document writes.** If the document does write `read_config.options`, the edit takes from it only the options that an edit may change, and merges them over the stored ones.

`plan` skips pre-flight in two cases:

- **A pipeline on a connection that the same files create or point elsewhere.** The check would run against a connection that is not there yet, or against the old one.
- **Any edit on a disabled connection.** There, pre-flight answers only that nothing can be created.

### Secrets in a plan

A plan never shows a secret's value. It says which variable the secret will be sent from and whether that variable is set.

A connection keeps its stored secret, and its variable is not read, unless the connection is new or one of its settings changes. The connection's roles, who may use it and its limit on runs do not count as settings here. If the document no longer names a secret, that secret is removed from the connection.

### Data loss in a plan

Pre-flight can find that the destination would hold less than the source has, such as a time with digits cut or a number rounded. What happens next depends on the pipeline:

- **A new pipeline.** The loss is an error until the pipeline's document accepts exactly those losses as `acknowledged_data_loss`. The plan prints the list to write.
- **A pipeline that already exists.** You can accept only a loss that a run found. The plan tells you when the pipeline's last run found a loss that nobody has accepted. Writing that list in the pipeline's document accepts it.
- **An edit.** If pre-flight finds a loss for an edit, the plan reports it and the edit is still saved. The next run then stops on the loss before it writes, and the document can accept it.

Leaving an acceptance out of a document does not withdraw it.

### Plan's exit codes and output

| Exit code | When |
|---|---|
| `0` | Nothing would change. |
| `2` | Something would change. |
| `1` | The plan has an error. With `--strict`, also when something could not be checked, or when a secret it would send has no variable set. |

`--json` prints the plan as one JSON document, for a CI step to read.

## Apply

`ferryman apply <directory>` prints the plan and then carries it out. At a terminal it asks once before it starts. Anywhere else it needs `--yes`.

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

`apply` does not apply a plan that has an error in it. Otherwise it sends each change as its own request to the API, as the app does, in this order:

1. connections;
2. pipelines;
3. statuses;
4. what `--prune` deletes.

`apply` exits `0` when everything was done and `1` when anything failed, was skipped or was refused. `--json` prints the plan and what was done as one JSON document. With `--json`, `apply` never asks for confirmation, so it needs `--yes`.

### Connections and secrets

**Connections are checked before they are saved.** `apply` checks a connection as the app does: that it connects, and what its credentials may do.

- A check that fails stops that connection.
- Anything that could not be checked, and any warning, is printed under the connection and stops nothing.
- The API limits how many checks a key may make each minute, and `apply` waits when the API tells it to.

**Secrets are read from their variables when they are sent.** That happens for a new connection, for a connection whose settings change, and for every connection with `--rotate-secrets`. If a variable is not set, that connection fails before anything is sent.

### Pipelines

Once the connections are done, `apply` plans the pipelines again. A pipeline on a connection that the files created in this run is pre-flighted at that point.

### Statuses

`apply` sets the final statuses after the pipelines, because a pipeline can't be created on a disabled connection.

- **A connection that the files pause or disable** is paused before anything else changes, so none of its pipelines start while `apply` works. A new one is paused as soon as it is created.
- **Order.** Once the pipelines are done, `apply` pauses or disables everything that the files pause or disable. Only then does it make anything active.
- **A new pipeline** whose document pauses or disables it gets that status as it is created.
- **Waiting.** When `apply` pauses or disables a pipeline it has just created and the API tells it to wait, it waits and tries again, up to four times. Apart from the connection check, this is the only place where `apply` waits.
- **Two-step changes.** Sometimes the API takes two steps, such as from disabled to paused (enabled, then paused). If the second step fails, the outcome says where the object was left.

Two cases involve a disabled connection, because you can't create a pipeline on one:

- **A disabled connection that the files make active or paused.** `apply` pauses it first. You can create pipelines on a paused connection, but none of them run. `apply` makes the connection active only at the end, once its pipelines match the files, and not at all while one of them failed to change.
- **A connection that the files disable while a pipeline in the files still has to be created on it.** `apply` pauses the connection instead and reports the connection as failed, so it exits `1`. The next `apply` creates the pipeline and disables the connection.

### When something fails

- **One failure does not stop the rest.** `apply` skips a pipeline whose connection failed and says so, and it carries out everything else.
- **`apply` is not one transaction.** Whatever was done before a failure stays done.
- **Run `apply` again to finish what is left.** Changes that already went through show as unchanged in the next plan. The exception is `--rotate-secrets`, which sends every secret again each time you pass it.
- **Each outcome is printed as it happens,** with any warning from the API under it, such as a replication slot or a staging table that the API could not clean up.
- **If `apply` is interrupted,** or can't read the deployment again part-way through, it says so. Everything it listed was done.

### Flags

Some things `apply` does only when you pass a flag:

| Flag | Without it | With it |
|---|---|---|
| `--allow-restarts` | `apply` refuses a connection's change that would restart pipelines, and names them. | It saves the change and restarts exactly the pipelines the plan named. If the server would restart any other, it refuses. |
| `--replace` | `apply` refuses to replace a pipeline. | It deletes the pipeline and creates it again. The pipeline's table in the destination is kept, and the pipeline starts from the beginning. See the conditions below. |
| `--prune` | Unmanaged objects are left alone. | `apply` deletes unmanaged pipelines, then unmanaged connections that no pipeline in the files uses. It deletes only those the plan showed, never one created while it ran. It never drops a table. It refuses a directory with no documents, which would delete everything. |
| `--rotate-secrets` | Stored secrets are kept. | `apply` sends every connection's secrets again from their variables. |

With `--replace`, `apply` deletes a pipeline only when it is sure that it can create the pipeline again as the files describe it:

- **Status.** A pipeline that is created again starts active. So `apply` replaces a paused or disabled pipeline only if its document says its status (`status: PAUSED`), and the pipeline gets that status as it is created. If the document has no status, `apply` refuses.
- **Pre-flight.** `apply` pre-flights the pipeline once more right before it deletes it. If the pre-flight could not be checked, `apply` does not delete the pipeline, because it can't know whether the pipeline could be created again.
- **Only what the plan showed.** `apply` deletes only a pipeline that the plan showed as replaced. If a new pipeline has been created under the same name since, `apply` leaves it alone.

No flag accepts a loss of data. You accept it with the `acknowledged_data_loss` list in the pipeline's document, as [the plan](#plan) describes.

### What the key needs

| To | The key needs |
|---|---|
| See the differences | `connections:view`, `pipelines:view` |
| Ask what a connection's change would restart | `connections:update`, and `pipelines:update` when it would restart any |
| Pre-flight a pipeline, or ask about an edit's settings | `connections:use`, and `pipelines:create` or, for a pipeline that exists, `pipelines:update` |
| Create, change or delete a connection | `connections:create`, `connections:update`, `connections:delete` |
| Create, change or delete a pipeline | `pipelines:create` and `connections:use`, `pipelines:update`, `pipelines:delete` |
| Pause, resume, disable or enable | `connections:update` for a connection, `pipelines:operate` for a pipeline |

A key that lacks what a check needs still gets every difference, with a line saying what was not checked. If a key may not ask about a change, it may not make that change either.

**Restricted connections.** A key may use a connection that is restricted to some teams in two cases:

- the key lists that connection, which you choose when you create the key;
- the key itself created or restricted the connection.

So a key can go on using a connection that `apply` creates with `access_teams`. To change or run a pipeline, a key needs the use of both of the pipeline's connections.

**Cloud credentials.** A key can use only a [cloud credential](./cloud-sign-in.md) that is open to everyone who can create connections.

## From staging to production

The same files create the same connections and pipelines in another deployment, given that deployment's secrets. Here is one way to work:

1. **Export staging once,** into a repository:

   ```bash
   mkdir -p ferryman
   docker run --rm --user "$(id -u):$(id -g)" \
     -e FERRYMAN_URL=https://staging.example.com/api -e FERRYMAN_API_KEY \
     -v "$PWD/ferryman":/files ghcr.io/ferryman-data/ferryman-api:<version> \
     ferryman export /files
   ```

   Read what it wrote. If a setting differs between the two deployments (a host, a database), change that line before production reads it, or keep a directory for each deployment.

2. **Change the files in a pull request,** and have CI plan them against staging. `plan` exits `2` when something would change, so a step that only reports treats `2` as success. `--strict` makes the step fail when a check could not be made:

   ```bash
   docker run --rm -e FERRYMAN_URL -e FERRYMAN_API_KEY -e CRM__PASSWORD \
     -v "$PWD/ferryman":/files:ro ghcr.io/ferryman-data/ferryman-api:<version> \
     ferryman plan --strict /files || [ $? -eq 2 ]
   ```

3. **Apply to staging when the pull request is merged.** Pass `--yes`, and pass each secret the files name from the CI system's own secrets:

   ```bash
   docker run --rm -e FERRYMAN_URL -e FERRYMAN_API_KEY -e CRM__PASSWORD -e WAREHOUSE__PASSWORD \
     -v "$PWD/ferryman":/files:ro ghcr.io/ferryman-data/ferryman-api:<version> \
     ferryman apply --yes /files
   ```

4. **Apply the same files to production,** with production's address, key and secrets. The first time, every object is a `create`. After that, `apply` changes only what differs.

Decide these for your own CI setup:

- **Which flags CI may pass.** Without `--allow-restarts`, `--replace` and `--prune`, CI can only add and edit. A change that needs one of them fails with a line saying which, and a person runs it.
- **Whether the files hold the whole deployment.** Anything no file has is `unmanaged` and left alone, so you can use files and the app side by side. With `--prune`, the files are the whole deployment.
- **What the key may do.** A key for `plan` needs less than a key for `apply` ([what the key needs](#what-the-key-needs)). A key limited to the CI system's addresses can't be used from anywhere else ([API keys](./using.md#api-keys)).
- **Statuses.** A document with no `status` leaves the object's status as it is, so the next apply does not undo a pause you made in the app. Write `status` where you want the files to decide it.

A change made in the app shows in the next `plan` as a difference, and the next `apply` sets it back to what the files say.

## The files

`export` writes one document per file. A file you write yourself can hold several, separated by `---`. Files may be in any directories under the one you name, except hidden ones. A few rules apply to the YAML:

- Only `true` and `false` are booleans (a column may be named `no`).
- A date or a time stays text, exactly as written (`14:30`).
- A number is one written in plain digits, with a sign or a decimal point if it has one. Anything else that YAML may take for a number (`010`, `1_000`, `0x1F`, `1e3`) is text.
- A mapping can't repeat a key. A file that writes the same key twice is refused.
- YAML's merge key (`<<`) is not read.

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

`spec` is what the API takes to create the object (`POST /api/connections`, `POST /api/pipelines`). The API's own reference is at `/api/docs`. The one difference is that a file uses names where the API takes ids:

- **A pipeline's `source` and `destination`** are connections' names.
- **A connection's `cloud_credential`** is a [cloud credential](./cloud-sign-in.md)'s name.
- **A connection's `access_teams`** are teams' names. The teams themselves are not in files, so create them in the app first. If you leave `access_teams` out, everyone who may use connections may use this connection. An empty list means admins only.
- **A secret** is never in a file. Where a connection has a secret (a password, a key, a token), the file names an environment variable instead: `password: { env: WAREHOUSE__PASSWORD }`.
- **A secret read from a [secret store](./secret-stores.md)** is written whole, because the file then holds no value: `password: { store: Production vault, secret: warehouse-password }`. These are the store's name and the secret's name in that store. No variable is read for such a secret. The key that applies the files can name a secret only in a store that is open to everyone who can edit connections.

### How export names a secret's variable

Export builds the variable's name from the connection and the setting, with two underscores between them. The password of `warehouse` is `WAREHOUSE__PASSWORD`.

If a connection's name is not lowercase words joined by single underscores (`Warehouse EU`), export appends a 16-character hash instead (`WAREHOUSE_EU_PASSWORD_3F9A01C2D47B55E0`). Two such names can otherwise give the same variable, and a variable must never pass from one connection to another, no matter which connections exist.

You can rename a variable as you like.

### What a file leaves out


- **A setting left at its default.** Export leaves out every pipeline setting that is at the API's default. For example, a pipeline's retry settings, its type-change policy (`type_change`) and its lineage columns are written only when they differ from the default. A connection's `config` is written whole.
- **`status`.** It is written, beside `name`, only for an object that is paused or disabled (`status: PAUSED`).
- **Anything the deployment created itself.** That covers ids, runs, when something last happened, and who accepted a loss of data. A pipeline's accepted losses are written as `acknowledged_data_loss`, the list alone.

Ferryman tells one file's object from another by its name, so each name appears once within a kind.
