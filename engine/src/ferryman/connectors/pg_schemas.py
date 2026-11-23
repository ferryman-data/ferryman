from psycopg2 import sql

from ferryman.connectors.base import FAILED, NOT_CHECKED, PASSED, AccessCheck
from ferryman.errors import PipelineConfigError

MAX_IDENTIFIER_BYTES = 63


def list_schemas(conn) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT nspname FROM pg_namespace "
            "WHERE nspname NOT LIKE 'pg\\_%' AND nspname <> 'information_schema' "
            "AND has_schema_privilege(nspname, 'USAGE') "
            "ORDER BY nspname"
        )
        schemas = [name for (name,) in cur.fetchall()]
    conn.rollback()
    return schemas


def create_schema(conn, name: str) -> None:
    if not name or not name.strip():
        raise PipelineConfigError("A schema name is required")
    if "\x00" in name:
        raise PipelineConfigError("A schema name cannot contain a NUL character")
    if len(name.encode("utf-8")) > MAX_IDENTIFIER_BYTES:
        raise PipelineConfigError(f"A schema name is at most {MAX_IDENTIFIER_BYTES} bytes; Postgres would cut it short")
    if name.lower().startswith("pg_") or name.lower() == "information_schema":
        raise PipelineConfigError(f"'{name}' is reserved for the database itself")
    try:
        with conn.cursor() as cur:
            cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(name)))
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def schema_access(conn, schema: str | None, *, create: bool) -> list[AccessCheck]:
    # What the connected user may do in the connection's schema (#288), from Postgres's own
    # privilege functions: usage, then reading its tables (a source) or creating tables in it (a
    # destination, `create`). Asks only, and leaves no transaction open.
    if not schema:
        return [
            AccessCheck(
                "May use its schema",
                NOT_CHECKED,
                "No schema is set: what it may do in one is checked when a pipeline names it.",
            )
        ]
    use = f"May use schema {schema}"
    then = f"May create tables in schema {schema}" if create else f"May read the tables in schema {schema}"
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT current_user, n.oid, has_schema_privilege(n.oid, 'USAGE'), has_schema_privilege(n.oid, 'CREATE') "
                "FROM (SELECT 1) one LEFT JOIN pg_namespace n ON n.nspname = %s",
                (schema,),
            )
            user, oid, usage, may_create = cur.fetchone()
            if oid is None:
                return [AccessCheck(use, FAILED, f"Schema {schema} does not exist in this database.")]
            if not usage:
                return [
                    AccessCheck(
                        use,
                        FAILED,
                        f"{user} has no USAGE on schema {schema}.",
                        f"GRANT USAGE ON SCHEMA {_ident(schema)} TO {_ident(user)};",
                    ),
                    AccessCheck(then, NOT_CHECKED, f"It can't be asked without USAGE on schema {schema}."),
                ]
            checks = [AccessCheck(use, PASSED)]
            if create:
                if may_create:
                    checks.append(AccessCheck(then, PASSED))
                else:
                    checks.append(
                        AccessCheck(
                            then,
                            FAILED,
                            f"{user} has no CREATE on schema {schema}.",
                            f"GRANT CREATE ON SCHEMA {_ident(schema)} TO {_ident(user)};",
                        )
                    )
                return checks
            cur.execute(
                # Any column counts, the whole table included: a pipeline copies the columns it is
                # granted, and which ones it picks is its own check.
                "SELECT count(*), count(*) FILTER (WHERE has_any_column_privilege(c.oid, 'SELECT')) "
                "FROM pg_class c WHERE c.relnamespace = %s AND c.relkind IN ('r', 'p', 'v', 'm', 'f')",
                (oid,),
            )
            tables, readable = cur.fetchone()
            if tables == 0:
                checks.append(AccessCheck(then, NOT_CHECKED, f"Schema {schema} has no tables yet."))
            elif readable == 0:
                checks.append(
                    AccessCheck(
                        then,
                        FAILED,
                        f"{user} may read none of the {tables:,} tables in schema {schema}.",
                        f"GRANT SELECT ON ALL TABLES IN SCHEMA {_ident(schema)} TO {_ident(user)};",
                    )
                )
            elif readable < tables:
                checks.append(AccessCheck(then, PASSED, f"{readable:,} of the {tables:,} tables in schema {schema}."))
            else:
                checks.append(AccessCheck(then, PASSED))
            return checks
    finally:
        conn.rollback()
