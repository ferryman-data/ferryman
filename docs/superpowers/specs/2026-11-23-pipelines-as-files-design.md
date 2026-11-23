# Pipelines and connections kept as files

Issue #425.

## Intent

Pipelines and connections are made in the web app, or one API call at a time. A data team that self-hosts expects to keep them as files: reviewed in a pull request, promoted from a staging deployment to production, and rebuilt from a repository. Nothing in Ferryman offers that, and it is compared against tools that do.

This adds a file format and a command, `ferryman`, that exports a deployment's pipelines and connections to files, shows what applying a set of files would change, and applies them. It is a client of the existing API with an API key, so permissions, validation and the audit log apply unchanged.

## Goals

- An existing deployment can be written out as files (`export`) and those files, applied to it unchanged, change nothing.
- The same files applied to another deployment make the same connections and pipelines there, given that deployment's secrets.
- `plan` says exactly what `apply` would do, and changes nothing.
- Nothing destructive happens without a flag naming it: no delete, no replacement of a pipeline, no restart from the beginning.
- A secret's value is never in a file, in the command's output or in its arguments.

## Non-goals

- A Terraform provider, or a client lighter than the API image. Either can be built later on the same format and API.
- Managing anything but connections and pipelines: users, roles, API keys, cloud credentials, alert channels, the organization.
- Marking or locking file-managed objects in the web app. `plan` shows drift; a marker needs a stored field and is left for later.
- Running, restarting or backfilling pipelines.
- Atomic apply. Each change is its own API call, as in the app.

## Anti-goals

- A second writer beside the API, or a second copy of its validation.
- A plan that hides a change, or an apply that does something the plan did not show.
- A default that deletes, replaces or restarts.

## Today (read 2026-11-23)

- **The API covers it.** `ConnectionCreate`/`ConnectionUpdate` and `PipelineCreate`/`PipelineUpdate` (`api/schemas.py`) carry every setting the app sets. Both have pause, resume, disable and enable routes.
- **A pipeline's connections, stream and `target_config` cannot be edited** (`PipelineUpdate` has no such fields).
- **Secrets are write-only.** `api/connections._store_secrets` stores a typed value and answers `kv:<id>`. It refuses a `kv:` value a client chose (400, "a secret reference cannot be set directly"), keeps a connection's own ref only while every other setting is unchanged, and otherwise asks for the value again.
- **Cloud credentials are outside an API key's reach** (`permissions.py`), and a connection names one by id; `GET /connections/cloud-credentials` lists those a caller may use, with names.
- **A connection edit can restart pipelines.** `PATCH /connections/{id}?dry_run=true` answers which, and the save takes `confirmed_restarts`.
- **A pipeline can lose data on a type change.** `POST /pipelines/validate` answers `data_loss`; create takes `acknowledged_data_loss`.
- **A connection's check** (#288) is `POST /connections/check`, enforced by the app only.
- **Connector settings and which are secrets** come from `GET /catalog/connectors` (`config_schema`, `x-secret`).
- **Packaging:** the engine's entry points are `ferryman-worker`, `-scheduler`, `-api` and `-rotate-secrets`. PyYAML is in the API image as a transitive dependency; `httpx` is a dev dependency only.

## Approaches

1. **A `ferryman` command in the engine package (chosen, by the maintainer).** Ships in the API image, so its version is the server's and it adds no image. Files are validated by the API's own models. Adds under 1 MB (measured: `httpx` and `httpcore`; PyYAML is already there).
2. **A separate client package and image.** Light to install, at the cost of a fifth image in the release, a second validation path and a client/server compatibility question. Left for later; the format would not change.
3. **Plan and apply as API routes.** One place for the diff, but a large new API surface, no atomicity gained, and a second way to write pipelines.

## Design

### The command

`ferryman <export|plan|apply> [options] <directory>`, module `ferryman.cli`, entry point `ferryman`.

- **Where it points:** `FERRYMAN_URL` (the API's address, including `/api` when behind the web image) and `FERRYMAN_API_KEY`, both from the environment. The key is never an argument.
- **Exit codes:** `0` done, or a plan with nothing to change; `2` a plan with changes; `1` an error or an apply that did not complete.
- **Output:** plain text, one line per object, to stdout; errors to stderr. `--json` prints the plan or result as JSON for a CI step to read.

### The files

A directory, read recursively: every `*.yaml` and `*.yml`, each holding one or more documents.

```yaml
apiVersion: ferryman/v1
kind: Connection
name: warehouse
spec:
  roles: [destination]
  connector: postgres
  config:
    host: db.internal
    port: 5432
    dbname: analytics
    user: loader
    password: { env: WAREHOUSE_PASSWORD }
  max_concurrent_runs: 4
---
apiVersion: ferryman/v1
kind: Pipeline
name: orders
spec:
  source: crm            # a Connection's name
  destination: warehouse
  stream: orders          # the table; its schema is read_config.namespace
  read_strategy: INCREMENTAL
  write_mode: MERGE
  delete_strategy: IGNORE
  primary_key_columns: [id]
  read_config: { namespace: public, cursor_column: updated_at }
  schedule_type: SLA_DRIVEN
  schedule_config: { sla_seconds: 3600, min_interval_seconds: 300 }
```

- **`spec` is the API's create body** with four substitutions: a pipeline's `source` and `destination` are connection names where the API takes ids; a connection's `cloud_credential` is a credential's name; its `access_roles` are role names (`GET /connections/access-roles`), not the ids the API stores; a secret setting is `{ env: NAME }`.
- **Validated offline first** by the API's own models (`ConnectionCreate`, `PipelineCreate`, with placeholder ids where a name stands) and, for a connection's settings and which are secrets, the connector registry's own schema, so a mistake is reported with its file and document before anything is asked of the server. Unknown keys are errors.
- **Names are identity.** A name appears once per kind across the directory. `previously: <old name>` on a document renames the object that has the old name; it is an error if both names exist.
- **`status`** (`ACTIVE`, `PAUSED`, `DISABLED`) is optional on both kinds. Absent, the object's status is not managed: apply leaves it as it is, and creates it active.
- **What compares equal** (from the builder's check of the code):
  - A pipeline's own settings (`max_retries`, `type_change`, `lineage_columns` and the like) left out mean the API's default and compare equal to it; export leaves a default out.
  - A connection's `config` is stored as sent, and the server's "settings changed" test is literal (only unset, null and empty are equal). Export writes it whole, and it is compared by that rule: dropping a default would read as a change and demand every secret.
  - A pipeline's `target_config` is stored with the destination's defaults filled in, on purpose. Export writes it whole; a file that leaves it out compares against what the API would fill in for it (asked of `POST /pipelines/validate`), never against nothing.

### Secrets

- Only a setting the connector's schema marks `x-secret` may be `{ env: NAME }`, and such a setting may be nothing else: a literal value there is an error ("a secret's value is never written in a file").
- The value is read from the environment of the machine running `apply`, at the moment it is sent.
- **When it is sent** (confirmed by the maintainer): when the connection is created; when any other setting of it changes, which the API requires; and for every connection when `--rotate-secrets` is given. Otherwise the connection's stored secret is left as it is, and a changed password in the environment is not seen.
- `plan` names each variable `apply` will need and whether it is set, without reading its value into the output.
- A missing variable fails that connection before anything is sent.

### Export

`ferryman export <directory>` writes one file per object: `connections/<name>.yaml`, `pipelines/<name>.yaml`. It refuses a directory that is not empty unless `--force`.

- Secrets are written as `{ env: <CONNECTION>_<SETTING> }` in upper snake case, a suggestion the user may rename.
- A connection the key may not use is still exported, with what the API shows of it.
- `status` is written only when it is not `ACTIVE`.
- Read-only answers (ids, `last_run`, `held_by`, `usable` and the like) are never written.

### Plan

`ferryman plan <directory>` reads the files and the deployment and prints, per object, one of:

| Line | Meaning |
|---|---|
| `create` | in the files, not in the deployment |
| `update` | both, and a setting differs; each differing setting is listed, old and new. A secret is never shown: "password: will be sent" |
| `replace` | a pipeline whose connections, stream, `target_config`, or the fixed parts of `read_config` (`namespace`, `options` that decide columns) differ, which the API cannot edit |
| `rename` | `previously` matched |
| `status` | only its status differs |
| `unmanaged` | in the deployment, not in the files |
| `unchanged` | counted, listed only with `--verbose` |

For what it would create or update it also asks the server, without changing anything:

- **a connection update:** the dry run, and lists the pipelines it would restart, with what each costs (a dropped slot, rows deleted). The API asks for the secret's value whenever another setting changes, dry run included, so plan sends it; with its variable unset, plan says the restarts could not be checked and why, and exits `1` only if `--strict`;
- **a pipeline create or update:** `POST /pipelines/validate`, and lists its errors and its `data_loss`. Validating an update needs the one API change this design makes: the route takes a `pipeline_id`, so a pipeline is not refused for writing the table it already writes (`places.others_writing` already has the exclusion, unused by this route);
- **an existing pipeline:** its `data_loss_unacknowledged`, the losses a run found.

These two routes ask for more than view: validate needs `pipelines:create`, the dry run `connections:update`. A key without them still gets the diff, with a line saying what was not checked.

A plan with an error in it exits `1`.

### Apply

`ferryman apply <directory>` computes the same plan, prints it, and carries it out: connections first, then pipelines, each in name order. Without `--yes` on a terminal it asks once before starting; without a terminal `--yes` is required.

- **A connection is checked before it is saved**, as the app does: `POST /connections/check` with what will be sent. A failed check stops that connection. What could not be checked, and a warning, are printed and do not stop it.
- **Restarts need `--allow-restarts`.** Without it a connection update the dry run says would restart pipelines is refused, naming them. With it, exactly the pipelines the plan showed are confirmed (`confirmed_restarts`); if the server names another at save time, that connection fails.
- **Replacement needs `--replace`.** Without it a `replace` is refused. With it the pipeline is deleted and created; the destination table is kept, and the new pipeline starts from the beginning.
- **Unmanaged objects are left alone.** `--prune` deletes unmanaged pipelines, then unmanaged connections no pipeline uses. Destination tables are never dropped.
- **Data loss is accepted in the file**, never by a flag: a pipeline whose validation lists `data_loss` is refused unless its document carries the same list as `acknowledged_data_loss`, which the plan prints ready to paste. A list that no longer matches is refused the same way. On a create or a replace the list goes in the create body. For an existing pipeline the API takes an acceptance only of exactly what a run found (`POST /pipelines/{id}/data-loss/acknowledge`): apply sends the file's list there when it equals the pipeline's `data_loss_unacknowledged`. Export writes a pipeline's accepted losses as that list, without who and when.
- **Status is set last.** A connection is created active, its pipelines made, and then its status set, since a disabled connection takes no new pipeline. A connection's status needs `connections:update`, a pipeline's `pipelines:operate`.
- **The check's rate limit** (20 a minute for a key) is the one place apply waits: on a 429 from `POST /connections/check` it waits the `Retry-After` and goes on.
- **A cloud credential a key may not attach** (one not open to every role) fails that connection, naming the credential.
- **A refusal by the API** (a run in progress, a permission, a conflict) fails that object with the API's words. Apply does not wait or retry.
- **One failure does not stop the rest:** objects that depend on a failed one (a pipeline on a connection that failed) are skipped and said so; the others are carried out. The exit code is `1` and the summary lists what was done, what failed and what was skipped. Running apply again finishes what is left.

### What the API key needs

`connections:view`, `connections:use` and `pipelines:view` for `export` and for `plan`'s diff; `pipelines:create` and `connections:update` for plan's checks of data loss and restarts; for `apply`, also the create, update, delete and operate permissions of what the files change. A restricted connection made in the app must be listed on the key, which is done when the key is made; one the key creates itself it may use (below). The guide says so.

### What changes in the engine and the images

- `ferryman.cli` (new), entry point `ferryman` in `engine/pyproject.toml`.
- `httpx` moves from the dev group to the dependencies; `pyyaml` is declared.
- The API image already installs the package's entry points; no Dockerfile or compose change is expected (to be confirmed by building it). No migration and no new setting.
- Two API changes:
  - `POST /pipelines/validate` takes an optional `pipeline_id` (above).
  - **A key that creates a connection may use it.** A key's restricted connections are otherwise a list fixed when the key is made (`connection_access.can_use`), so an apply that created a connection with `access_roles` would be refused its check, its edits and every pipeline on it. Creating a connection with an API key adds it to that key's list. The key supplied the connection's credentials itself, so it gains nothing it did not have. It comes with `apply`, the first thing that needs it.

## Delivery

Four pull requests, each with its tests and its part of the guide's new page (`docs/site/files.md`, linked from the README and `using.md`):

1. The format, its offline validation, and `export`.
2. `plan`.
3. `apply`, with `--allow-restarts`, `--replace`, `--prune` and `--rotate-secrets`.
4. An end-to-end check against the compose stack in CI, and the guide's page completed with a staging-to-production walk-through.

## Tests

- **Format:** each kind round-trips; an unknown key, a duplicate name, a literal secret, `{ env }` on a setting that is not a secret, a pipeline naming a connection no file or deployment has: each an error naming file and document.
- **Export then plan** against the same deployment says nothing changes, for every connector's connection the test suite can make, and with defaults left out.
- **Plan:** each line of the table above; a secret never appears in output, text or JSON; restarts and data loss are listed; exit codes.
- **Apply:** each flag's refusal without it and its effect with it; a failed connection skips its pipelines and the rest go on; a second apply finishes; `--rotate-secrets` sends each secret and nothing else changes; a missing variable; the API's refusal while a run is active.
- **The command runs against the real app in-process** (the FastAPI app as `httpx`'s transport, SQLite), not against mocks of the API, so a change to a route breaks its tests.
- **Permissions:** an API key without a needed permission gets the API's refusal, said plainly.

## Confirmed with the maintainer

- A command over the API in the engine package; a thin client later (2026-11-23).
- Secrets are sent on create, on a change to the connection's other settings, or with `--rotate-secrets` (2026-11-23).
- A key that creates a restricted connection may use it, an API change, over refusing to create one (2026-11-23).
- The designer's calls below, accepted as recommended (2026-11-23).

## The designer's calls

1. Names are identity, with `previously:` for a rename.
2. Unmanaged objects are reported; `--prune` deletes them.
3. A refused edit fails that object; apply never waits.
4. Nothing marks a file-managed object in the web app in this version (the earlier recommendation, "mark them", needs a stored field; left out).
5. `export` is in the first pull request.
6. Data loss is accepted by a list in the file, not a flag.
7. `status` is managed only when written.
8. One failure skips its dependents and the rest continue.
9. `FERRYMAN_URL` and `FERRYMAN_API_KEY` from the environment only.
10. From the builder's check: `access_roles` by role name; `config` and `target_config` exported whole; plan sends a secret for a dry run and degrades without it or without the permissions; validate takes a `pipeline_id`; status is set last; apply waits only on the check's rate limit.

## Left to the builder

- The argument parser (the standard library's is enough) and the module layout under `ferryman/cli/`.
- The plan's exact wording and JSON shape, provided no secret can reach either.
- How settings are compared for "unchanged" (the API's answer against the file after defaults are applied), provided export-then-plan is empty.
