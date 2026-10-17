from psycopg2 import sql

from dataroute.errors import PipelineConfigError

_MAX_IDENTIFIER_BYTES = 63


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
    if len(name.encode("utf-8")) > _MAX_IDENTIFIER_BYTES:
        raise PipelineConfigError(
            f"A schema name is at most {_MAX_IDENTIFIER_BYTES} bytes; Postgres would cut it short"
        )
    if name.lower().startswith("pg_") or name.lower() == "information_schema":
        raise PipelineConfigError(f"'{name}' is reserved for the database itself")
    try:
        with conn.cursor() as cur:
            cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(name)))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
