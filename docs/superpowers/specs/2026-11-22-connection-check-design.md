# A connection is checked before it is created or edited

Issue #288. The maintainer's decisions (2026-11-22) are on the issue and repeated under Decided. Built in one pull request with #484 (a connection's paused and disabled states), after it: both change the connection's form and page.

## Intent

Today a connection is saved first and tested afterward, from the list. A mistyped password is found there; then Edit, every secret typed again, save, test again. And nothing ever says whether the credentials may do what the connection is for: that is found by a pipeline failing.

Creating or editing a connection checks it first, where the person is, and saves only what passed.

## Decided

- **The check is part of saving,** not a button beside it. Create, or Save on an edit, opens a dialog that runs the check; the connection is saved only once it has passed.
- **Two things are checked:** that it connects, and that its credentials may do what its role needs. A source's rights for a source, a destination's for a destination, both for both.
- **A failed check prevents the save.** No "save anyway". The form stays open with what was typed until the check passes or the person cancels.
- **The check changes nothing in the database.** It asks what the credentials may do; it never creates a table, schema or row to find out. Where a database can't be asked, the check says what it could not check.
- **Every edit of a connection runs it,** a rename included. An edit that would restart pipelines says so as a warning in the same dialog, naming them, before anything is saved.
- **The Connections list's Test runs the same checks.**
- **Scope:** a connection's create and edit only. A pipeline's has pre-flight.

## Today (read 2026-11-22)

- `POST /connections/{id}/test` connects a saved connection as each role and answers `{ok, error}`, the first failure only. It needs `connections:test` and the access check; it is not audited and has no rate limit. It closes with `connector.close()` inside its `try`, where `engine/CLAUDE.md` says `close_quietly`.
- Create validates the settings against the schema, signs in to a cloud credential if one is chosen, and stores the secrets. It never connects. Nothing connects with settings that are not saved.
- An edit sends the stored `kv:` reference for a secret only while no other setting changed; `_store_secrets` refuses a reference that isn't the connection's own and demands every secret again once a setting changed. A check of an edit has to sit behind those guards, or it would send a stored password to a host just typed.
- The edit's dry run (`PATCH ?dry_run=true`) runs everything under the connection's row lock and rolls back. A network call inside it would hold that lock for up to 10 seconds a role.
- `connections:create` and `connections:update` do not imply `connections:test`.
- No connector asks what its credentials may do, beyond two places: `has_schema_privilege(…, 'USAGE')` when Postgres lists schemas, and `HAS_PERMS_BY_NAME` for SQL Server's change tracking. Sources and destinations: Postgres (both), SQL Server (both), Snowflake (destination), Blob Storage (source; Delta destination), Cosmos DB (source).
- Every connect goes through `check_endpoint` and is bounded by `CONNECT_TIMEOUT_SECONDS`.
- The app's dialog is `ConfirmDialog`; nothing lists several checks with their states. The list's Test answers in a toast.

## Approaches

1. **A route that checks and saves nothing, called by the form before it saves (chosen).** The check and the save are two requests; the dialog sits between them.
2. **The check inside create and update.** One request, and nothing saved unchecked by any client; but it connects while holding the connection's row lock, every test and script that saves a connection for a database not reachable from the API would fail, and there is nothing to show step by step.
3. **In the app only, with the saved connection's Test** (save, test, delete on failure). Saves what the decision says must not be saved.

## Design

### What a connector answers

A new hook on both base classes, called on a connected instance: `access_checks() -> list[AccessCheck]`. Each is what was asked in the person's words ("May read tables in schema src"), and one outcome:

- **passed**;
- **failed**, with the reason and, where there is one, the statement that grants it;
- **not checked**, with why (the database can't be asked without writing, or no schema is set to ask about).

Read-only by rule, as `cdc_prerequisite_problems` is: a statement that asks, never one that changes. A connector that adds nothing answers an empty list, and its connect is its check.

| Connector | Asked, where the settings name the place |
|---|---|
| Postgres source | usage of the schema; that it may read tables there |
| Postgres destination | usage of the schema and the right to create tables in it |
| SQL Server source | the right to read the schema's tables |
| SQL Server destination | the right to create tables, and to alter the schema |
| Snowflake destination | the role's usage of the schema and its right to create tables there (the database and warehouse are checked by the connect already) |
| Blob Storage source | reading the container is its connect (the listing it already makes) |
| Blob Storage, Delta destination | the right to write can't be asked without writing: not checked, saying so |
| Cosmos DB source | reading the database is its connect |

With no schema set on the connection there is no place to ask about: the check says it connects and that a pipeline's schema is checked when the pipeline is made. The exact statements are the builder's, each tried against its real database (CI has Postgres, SQL Server and a Snowflake account).

### The route

`POST /connections/check`: the body of a create, or of an edit with the `connection_id` it edits. It saves nothing and answers:

```
{ "ok": false,
  "checks": [
    {"role": "source", "check": "connect", "outcome": "passed", "detail": null},
    {"role": "source", "check": "May read tables in schema src", "outcome": "failed",
     "detail": "permission denied for schema src", "fix": "GRANT USAGE ON SCHEMA src TO app;"} ] }
```

- For each role: connect; if that fails, its other checks are not run; else `access_checks()`. `ok` is true when nothing failed. "Not checked" does not fail it.
- **Secrets:** resolved exactly as a save would. A create's are as typed. An edit's go through the same merge and the same `_store_secrets` guards as `update_connection`, without storing: a stored secret is used only for the connection it belongs to and only while no other setting changed.
- **No row lock is held while connecting.** The route reads what it needs and lets go before it connects.
- **Permission:** `connections:create` for a create; `connections:update` and the access check for an edit. Not `connections:test`: the check is part of saving, and may be run by whoever may save.
- **Limit:** each caller a bounded number of checks a minute (`api/throttle.py`, counted before the check), since the route connects to a host just typed.
- **Never audited,** as Test is not: nothing changed.
- A refusal's words go through the same care as Test's today: the connector's message, never a secret.

`POST /connections/{id}/test` runs the same checks on the saved connection and answers the same shape (keeping `ok` and `error`, the first failure, for clients that read them), and closes with `close_quietly`.

### The app

- **A check dialog** (new, built on `ConfirmDialog`): one line a check, by role, each running, passed, failed or not checked, with the reason and the fix under a failure.
- **Create:** Create connection opens it and runs the check. All passed (or not checked): the dialog's Create saves. Any failed: no save is offered; Back to the form closes the dialog with the form as it was; Check again runs it again.
- **Edit:** Save changes asks the dry run first, as now, then opens the dialog and runs the check. If the edit restarts pipelines, the dialog shows the warning that the "Restart pipelines" dialog shows today, naming them, under the checks; saving from it confirms those restarts (`confirmed_restarts`). One dialog, not two.
- **Test on the list:** opens the same dialog with the saved connection's checks, read-only, in place of the toast.
- The form's own refusals (a required field, the secret to type again) come first, as now: the dialog opens only on a form that could be saved.

### Guide and records

`docs/site/using.md` (connections), `connectors.md` (what each connector's check asks, and what it can't), `docs/decisions/api.md`, the rule lines in `engine/CLAUDE.md` (the hook, read-only; the route's guards) and `web/CLAUDE.md` (the dialog), `.github/copilot-instructions.md`.

## To confirm with the maintainer

4. **Where it is enforced.** As designed, the app always checks before it saves, and the API's create and update still save what they are sent: a script, a key or a test can save a connection without the check. Proposed: so. Enforcing it in the API means connecting inside every save, and refusing a connection whose database the API can't reach yet (an automation that makes connections ahead of the database; the tests' and the guide's own fixtures).
5. **"Not checked" does not block.** A check the database can't answer without a write (a Delta destination's right to write; a connection with no schema set) is shown as not checked and the save goes on, as decided for "says what it could not check". Confirming that reading, since it is the one way a connection is saved without every right confirmed.

## Tests

- **Each connector's `access_checks`,** on its real database: a user with the rights passes; one without fails with the reason; nothing is created (the catalog is the same before and after). Postgres and SQL Server in CI's containers, Snowflake on its account.
- **The route:** a create's body and an edit's; a failed connect skips that role's other checks; `ok` with a not-checked; the secrets' guards (a stored secret is not sent to a changed host; a foreign reference refused); nothing stored and no audit event; permissions for create and edit; the limit; no row lock held while a connector connects.
- **Test:** the same checks, the old fields kept.
- **App:** the dialog's states; create blocked by a failure and saved after a pass; Back to the form keeps what was typed; an edit's restart warning in the dialog and its confirmation; the list's Test in the dialog. End to end: a wrong password is refused in the dialog and nothing is saved; corrected, it saves.
- **Specs that change:** `e2e/connections.spec.ts` (create, edits, Test's toast), `access.spec.ts`, and `cloud-credentials.spec.ts`, which today saves a connection to a host that does not exist, through the form.

## Left to the builder

- Each connector's statements, the hook's and the outcome's names, and the limit's number.
- The dialog's layout, following the wizard's pre-flight line and `ConfirmDialog`.
