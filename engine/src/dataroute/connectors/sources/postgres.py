from datetime import datetime, timezone
from typing import Iterator

import psycopg2
from psycopg2 import sql

from dataroute.connectors.base import BaseSource, SourceSchema
from dataroute.enums import ReadStrategy
from dataroute.records import Record

_EXTRACT_ITERSIZE = 1000


class PostgresSource(BaseSource):
    name = "postgres"
    version = "1.0.0"
    supported_strategies = [ReadStrategy.FULL_LOAD, ReadStrategy.INCREMENTAL]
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

    def discover(self, stream: str) -> SourceSchema:
        schema_name, table = self._split_stream(stream)
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = %s AND table_name = %s "
                "ORDER BY ordinal_position",
                (schema_name, table),
            )
            columns = {name: dtype for name, dtype in cur.fetchall()}
        return SourceSchema(stream=stream, columns=columns)

    def extract(self, stream: str, state: dict | None) -> Iterator[Record]:
        schema_name, table = self._split_stream(stream)
        query = sql.SQL("SELECT * FROM {}.{}").format(
            sql.Identifier(schema_name), sql.Identifier(table)
        )
        params: list = []
        if state and state.get("cursor_value") is not None:
            operator = sql.SQL(">=") if state.get("inclusive") else sql.SQL(">")
            query = query + sql.SQL(" WHERE {} {} %s").format(
                sql.Identifier(state["cursor_column"]), operator
            )
            params.append(state["cursor_value"])

        cur = self._conn.cursor(name="dr_extract")
        cur.itersize = _EXTRACT_ITERSIZE
        try:
            cur.execute(query, params or None)
            col_names = None
            for row in cur:
                if col_names is None:
                    # Named cursors only populate description after the first fetch.
                    col_names = [desc.name for desc in cur.description]
                yield Record(
                    stream=stream,
                    data=dict(zip(col_names, row)),
                    extracted_at=datetime.now(timezone.utc),
                    record_key="",
                    content_hash="",
                )
        finally:
            cur.close()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
