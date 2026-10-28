# SQL Server / Azure SQL destination

A destination connector, `azuresql`, writing to SQL Server 2016 or later and Azure SQL Database
or Managed Instance, with the same contract, write modes, delete strategies and schema evolution
as the Postgres destination. It shares the source's name, display name, settings and sign-in
(a password or an Azure cloud credential), as `postgres` does.

## Behavior

Everything the destination contract promises, as Postgres does it:

| | |
|---|---|
| Write modes | `APPEND`, `MERGE`, `REPLACE` |
| Delete strategies | `IGNORE`, `HARD_DELETE`, `SOFT_DELETE` (and the same matrix) |
| CDC | `apply_changes`: deletes, `TRUNCATE`, and columns an event left out (Postgres's unchanged TOAST values) take the newest value any event in the batch sent, else the table's current one |
| Dedup | on the pipeline's key: one row per key per run, newest by staging order |
| Curated columns | `_extracted_at datetimeoffset(6) NOT NULL DEFAULT SYSDATETIMEOFFSET()`, `_deleted_at datetimeoffset(6) NULL` |
| Empty-snapshot guard | as Postgres |
| Schema evolution | add, widen, Stop or Rebuild (`docs/superpowers/specs/2026-10-28-schema-evolution-design.md`), markers as extended properties named `DataRoute` |
| Namespaces | schemas: listed, created from the wizard, `dbo` by default |

## Decisions

**Staging is text.** The staging table (`_dr_staging_<pipeline hex>`, in the connection's
schema) holds every business column as `nvarchar(max)`, plus `_dr_extracted_at`, `_dr_operation`,
`_dr_absent` (a JSON array) and `_dr_seq bigint IDENTITY`. Rows go in with pyodbc's
`fast_executemany`; the merge converts each column with `CONVERT(<type>, value, <style>)`: ISO
8601 for dates and times (style 126 and 127), `0x…` hex for binary (style 1), plain decimal
notation for numbers. pyodbc types each parameter from the first row it sees, so typed staging
fails on a NULL first value or mixed Python types; text with explicit styles converts the same
way every time, verified on SQL Server 2022. A value that doesn't convert is a
`PipelineConfigError` naming the column (found with `TRY_CONVERT`), never SQL Server's message,
which carries the value.

**Types** (from the source schema's canonical Postgres names):

| Source | SQL Server |
|---|---|
| `smallint`, `integer`, `bigint` | `smallint`, `int`, `bigint` |
| `numeric(p,s)` | `decimal(p,s)`, p at most 38; unbounded `numeric` is `decimal(38,18)` |
| `real`, `double precision` | `real`, `float` |
| `boolean` | `bit` |
| `character varying(n)`, `character(n)` | `nvarchar(n)`, `nchar(n)` up to 4000, else `nvarchar(max)` |
| `text`, and anything without an equivalent (`interval`, `inet`, enums, `time with time zone`) | `nvarchar(max)` |
| `json`, `jsonb`, arrays | `nvarchar(max)` holding JSON text |
| `date`, `time(p)`, `timestamp(p)`, `timestamptz(p)` | `date`, `time(p)`, `datetime2(p)`, `datetimeoffset(p)` |
| `uuid` | `uniqueidentifier` |
| `bytea` | `varbinary(max)` |

**Keys.** A text key column is `nvarchar(450) COLLATE Latin1_General_100_BIN2` (an index can't
hold `max`, and the default collation, `SQL_Latin1_General_CP1_CI_AS`, makes `'abc'` and `'ABC'`
one key: a merge would overwrite the wrong row), a binary key `varbinary(900)`. Joins compare
each column in its own collation. Trailing spaces still compare equal under any collation
(`'a' = 'a '`), so two such keys are one: a limit.

**No `MERGE` statement.** Writes are an `UPDATE` from the deduped rows, then an `INSERT … WHERE
NOT EXISTS`, in one transaction. T-SQL's `MERGE` has a long record of defects, and DataRoute
already guarantees one writer per table (one active run per pipeline, and no two pipelines on
one table), so `HOLDLOCK` isn't needed.

**The staging lock** is `sp_getapplock` with `@LockOwner = 'Session'`, held until `close()`, the
counterpart of Postgres's advisory lock.

**Names** may be 128 characters: SQL Server refuses a longer one rather than cutting it, so it is
checked when the pipeline is created (`max_name_chars`, beside `max_name_bytes`).

**Rebuild:**
1. Converts in place when every stored value converts and back unchanged (`TRY_CONVERT` both
   ways, compared with the stored value); a conversion SQL Server doesn't allow at all (error 529)
   isn't convertible. Then `ALTER TABLE … ALTER COLUMN`, restating the column's nullability and
   collation, which `ALTER COLUMN` otherwise resets. A failed `ALTER COLUMN` (an index, a
   constraint) rolls back its whole transaction, savepoints included, and an implicit transaction
   opens straight after, so `XACT_STATE()` still reads 1 (measured on SQL Server 2022). The work
   before it is committed first, and the attempt runs in a transaction of its own; a failure is
   a keep.
2. Else `sp_rename` keeps the old column as `<column>_before_<yyyymmdd>` (128 characters at most)
   and `ADD` puts the new one in, both marked with an extended property.
3. Refilled as on Postgres.

A view on SQL Server reads its columns by name, so after a rebuild it reads the new column:
unlike on Postgres there is nothing to refuse. A schema-bound view or a computed column blocks
both the conversion and the rename, and is a `PipelineConfigError`.

**Key size.** A row whose key is longer than its index takes (error 1946: 900 bytes for the
clustered primary key DataRoute creates, so two text key columns of 300 characters) is a
`PipelineConfigError`, never a retried failure.

**Permissions:** `db_ddladmin`, `db_datareader` and `db_datawriter`, measured with a login holding
only those: schema creation, the app lock, extended properties and `sp_rename` all work under them.

**Sign-in:** as the source: SQL authentication over TLS, or an Azure credential's token through
`SQL_COPT_SS_ACCESS_TOKEN` with ODBC pooling off. The connection helpers move from the source
into `connectors/sqlserver.py`, shared by both.

**Not pinned:** like the source, the destination connects by name (Azure SQL refuses a login
made to an IP address), after `check_endpoint(destination=True)`.

## Out of scope

- Columnstore or partitioned target tables: DataRoute creates a rowstore table; one created by
  hand is written to as it is.
- Native `json` (SQL Server 2025) and `vector` types.
