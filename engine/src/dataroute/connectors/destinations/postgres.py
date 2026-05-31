from typing import Iterator

import psycopg2
from psycopg2 import extras, sql

from dataroute.connectors.base import BaseDestination, SourceSchema, WriteResult
from dataroute.enums import DeleteStrategy, WriteMode
from dataroute.records import Record

_META_COLUMNS = ("_dr_record_key", "_dr_content_hash", "_dr_extracted_at")
_STAGING_PREFIX = "_dr_staging_"

_TYPE_MAP = {
    "integer": "integer",
    "bigint": "bigint",
    "smallint": "smallint",
    "boolean": "boolean",
    "numeric": "numeric",
    "double precision": "double precision",
    "real": "real",
    "text": "text",
    "date": "date",
    "timestamp with time zone": "timestamp with time zone",
    "timestamp without time zone": "timestamp without time zone",
    "jsonb": "jsonb",
    "json": "json",
    "uuid": "uuid",
}


def _ddl_type(data_type: str) -> str:
    return _TYPE_MAP.get(data_type, "text")


class PostgresDestination(BaseDestination):
    name = "postgres"
    version = "1.0.0"
    supported_write_modes = [WriteMode.APPEND, WriteMode.MERGE, WriteMode.REPLACE]
    supported_delete_strategies = [DeleteStrategy.IGNORE, DeleteStrategy.HARD_DELETE]
    config_schema = {
        "type": "object",
        "properties": {
            "host": {"type": "string"},
            "port": {"type": "integer"},
            "dbname": {"type": "string"},
            "user": {"type": "string"},
            "password": {"type": "string", "x-secret": True},
            "sslmode": {"type": "string"},
            "schema": {"type": "string"},
        },
        "required": ["host", "dbname", "user"],
    }

    def __init__(self) -> None:
        self._conn = None
        self._schema = "public"

    def connect(self, config: dict) -> None:
        self._schema = config.get("schema", "public")
        self._conn = psycopg2.connect(
            host=config["host"],
            port=config.get("port", 5432),
            dbname=config["dbname"],
            user=config["user"],
            password=config.get("password"),
            sslmode=config.get("sslmode"),
        )

    def _split_stream(self, stream: str) -> tuple[str, str]:
        if "." in stream:
            schema, table = stream.split(".", 1)
            return schema, table
        return self._schema, stream

    def _staging_ident(self, staging_table: str):
        return sql.Identifier(self._schema, staging_table)

    def _column_defs(self, schema: SourceSchema):
        defs = [
            sql.SQL("{} {}").format(sql.Identifier(name), sql.SQL(_ddl_type(dtype)))
            for name, dtype in schema.columns.items()
        ]
        defs.append(sql.SQL("_dr_record_key text"))
        defs.append(sql.SQL("_dr_content_hash text"))
        defs.append(sql.SQL("_dr_extracted_at timestamptz"))
        return defs

    def prepare_staging_table(
        self, staging_table: str, stream: str, current_schema: SourceSchema
    ) -> None:
        final_schema, final_table = self._split_stream(stream)
        base_defs = self._column_defs(current_schema)
        staging_defs = base_defs + [
            sql.SQL("_dr_operation text"),
            sql.SQL("_dr_seq bigint GENERATED ALWAYS AS IDENTITY"),
        ]
        with self._conn.cursor() as cur:
            cur.execute(
                sql.SQL("DROP TABLE IF EXISTS {}").format(self._staging_ident(staging_table))
            )
            cur.execute(
                sql.SQL("CREATE TABLE {} ({})").format(
                    self._staging_ident(staging_table), sql.SQL(", ").join(staging_defs)
                )
            )
            cur.execute(
                sql.SQL(
                    "CREATE TABLE IF NOT EXISTS {} ({}, UNIQUE (_dr_record_key))"
                ).format(
                    sql.Identifier(final_schema, final_table),
                    sql.SQL(", ").join(base_defs),
                )
            )
        self._conn.commit()

    def write_staging(self, staging_table: str, records: Iterator[Record]) -> None:
        records = list(records)
        if not records:
            return
        with self._conn.cursor() as cur:
            # Authoritative column set from the staging table — records may carry
            # different keys (e.g. a CDC DELETE event has only the PK).
            data_cols = self._data_columns(cur, self._schema, staging_table)
            all_cols = data_cols + list(_META_COLUMNS) + ["_dr_operation"]
            rows = [
                [r.data.get(c) for c in data_cols]
                + [r.record_key, r.content_hash, r.extracted_at,
                   r.operation.value if r.operation is not None else None]
                for r in records
            ]
            insert = sql.SQL("INSERT INTO {} ({}) VALUES %s").format(
                self._staging_ident(staging_table),
                sql.SQL(", ").join(sql.Identifier(c) for c in all_cols),
            )
            extras.execute_values(cur, insert.as_string(cur), rows)
        self._conn.commit()

    def _data_columns(self, cur, schema: str, table: str) -> list[str]:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s "
            "ORDER BY ordinal_position",
            (schema, table),
        )
        return [name for (name,) in cur.fetchall() if not name.startswith("_dr_")]

    def merge_to_final(
        self,
        staging_table: str,
        stream: str,
        primary_key_columns: list[str],
        write_mode: WriteMode,
        delete_strategy: DeleteStrategy,
    ) -> WriteResult:
        if delete_strategy == DeleteStrategy.SOFT_DELETE:
            raise NotImplementedError("SOFT_DELETE is not supported in v1")

        final_schema, final_table = self._split_stream(stream)
        final_ident = sql.Identifier(final_schema, final_table)
        staging_ident = self._staging_ident(staging_table)

        with self._conn.cursor() as cur:
            data_cols = self._data_columns(cur, self._schema, staging_table)
            all_cols = data_cols + list(_META_COLUMNS)
            col_list = sql.SQL(", ").join(sql.Identifier(c) for c in all_cols)

            cur.execute(sql.SQL("SELECT count(*) FROM {}").format(staging_ident))
            staged = cur.fetchone()[0]

            if write_mode == WriteMode.REPLACE:
                cur.execute(sql.SQL("TRUNCATE {}").format(final_ident))

            if write_mode == WriteMode.MERGE:
                update_cols = data_cols + ["_dr_content_hash", "_dr_extracted_at"]
                set_clause = sql.SQL(", ").join(
                    sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(c))
                    for c in update_cols
                )
                statement = sql.SQL(
                    "INSERT INTO {final} ({cols}) SELECT {cols} FROM {staging} "
                    "ON CONFLICT (_dr_record_key) DO UPDATE SET {set_clause} "
                    "WHERE {final}._dr_content_hash <> EXCLUDED._dr_content_hash"
                ).format(final=final_ident, cols=col_list, staging=staging_ident, set_clause=set_clause)
            else:
                statement = sql.SQL(
                    "INSERT INTO {final} ({cols}) SELECT {cols} FROM {staging}"
                ).format(final=final_ident, cols=col_list, staging=staging_ident)

            cur.execute(statement)
            written = cur.rowcount

            if delete_strategy == DeleteStrategy.HARD_DELETE:
                cur.execute(
                    sql.SQL(
                        "DELETE FROM {final} WHERE _dr_record_key NOT IN "
                        "(SELECT _dr_record_key FROM {staging})"
                    ).format(final=final_ident, staging=staging_ident)
                )

        self._conn.commit()
        return WriteResult(
            records_written=written,
            records_skipped=staged - written,
            bytes_written=0,
        )

    def apply_changes(
        self,
        staging_table: str,
        stream: str,
        primary_key_columns: list[str],
        delete_strategy: DeleteStrategy,
    ) -> WriteResult:
        if delete_strategy == DeleteStrategy.SOFT_DELETE:
            raise NotImplementedError("SOFT_DELETE is not supported in v1")

        final_schema, final_table = self._split_stream(stream)
        final_ident = sql.Identifier(final_schema, final_table)
        staging_ident = self._staging_ident(staging_table)

        with self._conn.cursor() as cur:
            data_cols = self._data_columns(cur, self._schema, staging_table)
            all_cols = data_cols + list(_META_COLUMNS)
            col_list = sql.SQL(", ").join(sql.Identifier(c) for c in all_cols)

            # For HARD_DELETE we collapse all events (latest per key may be a DELETE).
            # For IGNORE we collapse only non-DELETE events, so a prior insert/update
            # survives a later ignored delete.
            collapse_filter = (
                sql.SQL("")
                if delete_strategy == DeleteStrategy.HARD_DELETE
                else sql.SQL("WHERE _dr_operation IS DISTINCT FROM 'DELETE'")
            )
            latest = sql.SQL(
                "SELECT DISTINCT ON (_dr_record_key) {cols}, _dr_operation FROM {staging} "
                "{filter} ORDER BY _dr_record_key, _dr_seq DESC"
            ).format(cols=col_list, staging=staging_ident, filter=collapse_filter)

            if delete_strategy == DeleteStrategy.HARD_DELETE:
                cur.execute(
                    sql.SQL(
                        "DELETE FROM {final} WHERE _dr_record_key IN "
                        "(SELECT _dr_record_key FROM ({latest}) l WHERE _dr_operation = 'DELETE')"
                    ).format(final=final_ident, latest=latest)
                )

            update_cols = data_cols + ["_dr_content_hash", "_dr_extracted_at"]
            set_clause = sql.SQL(", ").join(
                sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(c)) for c in update_cols
            )
            cur.execute(
                sql.SQL(
                    "INSERT INTO {final} ({cols}) "
                    "SELECT {cols} FROM ({latest}) l WHERE _dr_operation IS DISTINCT FROM 'DELETE' "
                    "ON CONFLICT (_dr_record_key) DO UPDATE SET {set_clause}"
                ).format(final=final_ident, cols=col_list, latest=latest, set_clause=set_clause)
            )
            written = cur.rowcount

        self._conn.commit()
        return WriteResult(records_written=written, records_skipped=0, bytes_written=0)

    def cleanup_stale_staging_tables(self, active_pipeline_ids: list[str]) -> int:
        active = {pid.replace("-", "") for pid in active_pipeline_ids}
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = %s",
                (self._schema,),
            )
            staging_tables = [
                name for (name,) in cur.fetchall() if name.startswith(_STAGING_PREFIX)
            ]
            dropped = 0
            for name in staging_tables:
                suffix = name[len(_STAGING_PREFIX):]
                if suffix not in active:
                    cur.execute(
                        sql.SQL("DROP TABLE IF EXISTS {}").format(
                            sql.Identifier(self._schema, name)
                        )
                    )
                    dropped += 1
        self._conn.commit()
        return dropped

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
