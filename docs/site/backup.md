# Backup and restore

Ferryman keeps everything it knows in one PostgreSQL database, the control plane. A backup of that database and a copy of one key are all you need to bring a deployment back.

## What to back up

| What | Where it is | Why |
|---|---|---|
| The control-plane database | The `pgdata` volume of the [compose file](./deployment.md#one-machine-with-docker-compose), or the Postgres you run | Connections and their encrypted passwords, pipelines, jobs, each pipeline's place in its source (its checkpoint), run history, alerts, users, roles, teams, API keys and the audit log. |
| `FERRYMAN_SECRET_KEY` | Your `.env` file, or wherever you set it | It decrypts the stored passwords. The database is no use for running pipelines without the key it was written under. If you have [rotated the key](./operations.md), keep every key the variable lists. |
| The rest of your settings | Your `.env` file and your copy of the compose file | `POSTGRES_PASSWORD`, `FERRYMAN_API_SESSION_SECRET`, the single sign-on client's secret and any [setting](./configuration.md) you added. These can be made again, but a restore is quicker with them. |

Keep the key apart from the database's backup. Whoever holds both can read every stored password.

A backup of Ferryman is not a backup of your data. The tables Ferryman writes live in your destinations, and the rows it reads live in your sources. Back those up as you would any database. Ferryman stores no rows from either.

Nothing else needs a backup. The workers hold a run's staging files only while it runs, and the web image holds nothing.

## Take a backup

Use `pg_dump`. It reads one consistent moment of the database while Ferryman keeps running, so you don't have to stop anything.

With the compose file:

```bash
docker compose -f docker-compose.release.yml exec -T db \
  pg_dump -U postgres -Fc ferryman > ferryman-$(date +%F).dump
```

With a Postgres of your own, run `pg_dump -Fc` against the database that `FERRYMAN_DB_URL` names, or use your provider's backups. Point-in-time recovery is the better choice where you have it, because it brings back a later moment than last night's dump.

Take a backup on a schedule, at least once a day, and copy each one off the machine. Take one before every upgrade too. Write down the `FERRYMAN_VERSION` each backup was taken on.

A copy of the `pgdata` volume is a backup only if the `db` container was stopped while you copied it. A copy of a running Postgres's files may not start.

## Restore

Restore onto the same Ferryman version the backup was taken on, with the same `FERRYMAN_SECRET_KEY`.

A restored database is an older Ferryman, and three things in it must not go live before you have looked at them:

- **Its accounts and API keys.** A user you removed since the backup can sign in again, a key you revoked works again, and a changed password is the old one.
- **Its job runs.** A job run that was going when the backup was taken carries on from where the backup has it. Its [SQL steps](./using.md#sql-steps) are free SQL, which Ferryman can't match on a key, so a statement that already ran after the backup would run a second time.
- **Its pipelines and connections.** A pipeline you deleted since the backup is back with its schedule, and a connection you pointed at another server points at the old one again. Once the scheduler starts, such a pipeline runs against the old place. A `REPLACE` or `HARD_DELETE` pipeline removes rows there, whatever that table is used for now.

So a restore goes in two parts. First bring back only the API and the web app, closed to everyone but you. Then, once you have reviewed all three, start the workers and the scheduler and let people in.

1. **Close the way in.** Stop the TLS proxy in front of the web port, or limit it to your own address. The web port itself is published on `127.0.0.1` only, so nobody reaches it without the proxy.
2. **Restore the database** (below).
3. **Start the API and the web app only:**

   ```bash
   docker compose -f docker-compose.release.yml up -d web
   ```

   That starts the database, the migration, the API and the web app. No worker and no scheduler are running, so nothing is read, written or queued.
4. **Review.** Everything is as it was at the backup, so anything you have changed since has to be changed again, before it can act. Sign in and go through:
   - **Users, Roles, Teams and API keys.** Delete or revoke what should not be back, and set the passwords that have changed. Someone you moved to a lesser role or took out of a team has the old role and the old team again, and a connection you restricted to a team is open as it was.
   - **Connections.** Point each one you have moved since the backup at where it should be now, and enter the passwords that have changed.
   - **Pipelines.** Delete the ones you had deleted since the backup. Disable any you are not sure of. Disabling stops everything; pausing stops only the schedule, and a run that was asked for by hand still starts.
   - **Jobs.** Delete the ones you had deleted and pause the ones you had paused. Read the SQL of the rest, because each step has the statement it had at the backup. If a job run is still running and one of its SQL steps may already have run since the backup, cancel that run unless the step is safe to run twice. You can run the job again afterwards, from the step you choose.
   - **Runs.** Cancel any queued or running run you don't want to start when the workers do.
5. **Start the rest and open the way in:**

   ```bash
   docker compose -f docker-compose.release.yml up -d
   ```

**Restoring into the stack the backup came from**, to go back to an earlier moment. Stop everything that uses the database and replace it:

```bash
docker compose -f docker-compose.release.yml stop web api worker scheduler
docker compose -f docker-compose.release.yml exec -T db dropdb -U postgres --force ferryman
docker compose -f docker-compose.release.yml exec -T db createdb -U postgres ferryman
docker compose -f docker-compose.release.yml exec -T db \
  pg_restore -U postgres -d ferryman --no-owner < ferryman-2026-01-31.dump
```

**Restoring onto a new machine**, after losing the old one. Put the compose file and your `.env` in a directory, with the old `FERRYMAN_SECRET_KEY` and `FERRYMAN_VERSION`. Start only the database and restore into it:

```bash
docker compose -f docker-compose.release.yml up -d --wait db
docker compose -f docker-compose.release.yml exec -T db \
  pg_restore -U postgres -d ferryman --no-owner < ferryman-2026-01-31.dump
```

`POSTGRES_PASSWORD` may be a new one here, since the new volume takes whatever `.env` holds. Leave the `FERRYMAN_SEED_*` lines out, because the accounts come back with the backup.

**With a Postgres of your own**, stop the API, the scheduler, the workers and the web app, restore the database by your own means, and follow the same order: the API and the web app first, closed to others, then the review, then the scheduler and the workers.

To check that the key matches the backup, open **Connections** and press **Test** on one that signs in with a password. If it connects, the key is the right one.

## After a restore

The database is now as it was when the backup was taken. Your sources and destinations are not: they kept changing. Ferryman is built to catch up from there, and a few things need your eye.

- **A pipeline catches up on its next run.** It reads on from the checkpoint in the backup, so it reads again what it had already copied since then. Every write is matched on the pipeline's key, so reading rows a second time adds no duplicates. The first runs after a restore are larger than usual.
  - A pipeline with a schedule gets that run by itself.
  - A pipeline whose schedule is **Manual**, or a job with no schedule, waits for you to run it.
  - A pipeline that was paused or disabled in the backup is paused or disabled again.
- **A PostgreSQL `CDC` pipeline that has run since the backup reads its whole table again** on its first run. Its replication slot has moved past the backup's place and can't replay from it, so Ferryman takes a new snapshot. Allow for the time and the load on the source.
- **A pipeline's run that was going when the backup was taken** comes back as still running. Ferryman finds that no worker holds the run and retries it, which uses up one of its retries. If the run has no retries left, it ends Failed, and if it was a step of a job run, that job run fails with it.
  - Look through **Runs** for failures once the stack is up, and run those pipelines or retry those jobs.
  - A SQL step that was running is not retried unless its author gave it retries. Without retries its job run fails, because Ferryman can't know whether the statement finished.
- **Run history, alerts and audit events since the backup are gone.** Nothing can bring them back.
- **Anything created since the backup is gone from Ferryman.** Create those connections and pipelines again. A pipeline's table is still in the destination, and the new pipeline loads onto it. If you keep your connections and pipelines [as files](./files.md), `ferryman apply` puts them back.
  - A PostgreSQL `CDC` pipeline that was created since the backup has left its replication slot on the source, where it holds back WAL. Ferryman no longer knows the slot, so [drop it yourself](./operations.md).
- **Anything deleted since the backup is back.** You have dealt with most of it in the review above. Alert channels are back too: delete them again.
  - A pipeline that is back, and whose table you dropped when you deleted it, has a checkpoint for a table that no longer exists. Delete the pipeline again, or use **Restart from…** to read from the beginning.
- **An alert channel whose address you changed since the backup has the old address again.** Enter the current one.

When you can't tell how far a destination table and its pipeline have drifted apart, **Restart from…** the beginning is always safe. It reads the whole table again and matches every row on the key.

## Try a restore before you need one

A backup you have never restored is a guess. Try one on another machine now and then, with care: a second Ferryman started from your backup has the same pipelines, the same passwords and the same schedules as the first. It would read the same sources, write the same tables and take the same replication slots.

So start only the database, and look at it with `psql`:

```bash
docker compose -f docker-compose.release.yml up -d --wait db
docker compose -f docker-compose.release.yml exec -T db \
  pg_restore -U postgres -d ferryman --no-owner < ferryman-2026-01-31.dump
docker compose -f docker-compose.release.yml exec db \
  psql -U postgres -d ferryman -c "SELECT count(*) FROM pipelines"
```

If you want to see the web app on the copy too, start it on a machine that can't reach your sources and destinations.
