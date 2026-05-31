import re
import select
from datetime import datetime, timezone
from typing import Iterator

import psycopg2
from psycopg2 import sql
from psycopg2.extras import REPLICATION_LOGICAL, LogicalReplicationConnection

from dataroute.connectors.base import BaseSource, SourceSchema
from dataroute.enums import Operation, ReadStrategy
from dataroute.records import Record

_EXTRACT_ITERSIZE = 1000
_CDC_POLL_TIMEOUT = 1.0

# test_decoding output: "table <schema>.<table>: <OP>: col[type]:value col[type]:value"
_CHANGE_RE = re.compile(
    r'^table (?P<schema>[^.]+)\.(?P<table>.+?): (?P<op>INSERT|UPDATE|DELETE): (?P<cols>.*)$'
)
_COL_RE = re.compile(
    r"(?P<name>[^\[ ]+)\[(?P<type>[^\]]+)\]:(?P<val>'(?:[^']|'')*'|[^ ]+)"
)
_OP_MAP = {"INSERT": Operation.INSERT, "UPDATE": Operation.UPDATE, "DELETE": Operation.DELETE}


def _lsn_to_int(lsn: str) -> int:
    hi, lo = lsn.split("/")
    return (int(hi, 16) << 32) + int(lo, 16)


def _parse_value(type_name: str, raw: str):
    if raw == "null":
        return None
    if raw.startswith("'"):
        return raw[1:-1].replace("''", "'")
    # Coerce integer types so record_key (hash of PK values) matches other strategies;
    # other types ride on Postgres literal coercion at insert time.
    if "int" in type_name:
        return int(raw)
    return raw


class PostgresSource(BaseSource):
    name = "postgres"
    version = "1.0.0"
    supported_strategies = [ReadStrategy.FULL_LOAD, ReadStrategy.INCREMENTAL, ReadStrategy.CDC]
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
        self._config = None
        self._last_lsn = None

    def _connect_kwargs(self) -> dict:
        c = self._config
        return dict(
            host=c["host"],
            port=c.get("port", 5432),
            dbname=c["dbname"],
            user=c["user"],
            password=c.get("password"),
            sslmode=c.get("sslmode"),
        )

    def connect(self, config: dict) -> None:
        self._config = config
        self._schema = config.get("schema", "public")
        self._conn = psycopg2.connect(**self._connect_kwargs())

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
        if state and "slot" in state:
            yield from self._extract_cdc(stream, state)
        else:
            yield from self._extract_query(stream, state)

    def _extract_query(self, stream: str, state: dict | None) -> Iterator[Record]:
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

    def _extract_cdc(self, stream: str, state: dict) -> Iterator[Record]:
        schema_name, table = self._split_stream(stream)
        slot = state["slot"]
        prior_lsn = state.get("lsn")

        with self._conn.cursor() as cur:
            cur.execute("SELECT pg_current_wal_lsn()")
            upto = _lsn_to_int(cur.fetchone()[0])
            cur.execute(
                "SELECT 1 FROM pg_replication_slots WHERE slot_name = %s", (slot,)
            )
            slot_exists = cur.fetchone() is not None
        self._conn.rollback()

        repl = psycopg2.connect(
            connection_factory=LogicalReplicationConnection, **self._connect_kwargs()
        )
        try:
            rcur = repl.cursor()
            if not slot_exists:
                rcur.create_replication_slot(
                    slot, slot_type=REPLICATION_LOGICAL, output_plugin="test_decoding"
                )
            rcur.start_replication(slot_name=slot, decode=True, start_lsn=prior_lsn or 0)
            # Confirm everything through the last applied LSN AFTER the stream is
            # started, so the slot's confirmed_flush advances and WAL ≤ prior_lsn is
            # released. (Sent before start_replication it silently does nothing.)
            if prior_lsn is not None:
                rcur.send_feedback(flush_lsn=prior_lsn, force=True)
            while True:
                msg = rcur.read_message()
                if msg is None:
                    if not select.select([repl], [], [], _CDC_POLL_TIMEOUT)[0]:
                        break
                    continue
                record = self._parse_change(msg.payload, stream, schema_name, table)
                if record is not None:
                    yield record
                if msg.data_start >= upto:
                    break
            self._last_lsn = upto
        finally:
            repl.close()

    def _parse_change(self, payload, stream, schema_name, table) -> Record | None:
        match = _CHANGE_RE.match(payload)
        if match is None:  # BEGIN / COMMIT / other
            return None
        if match.group("schema") != schema_name or match.group("table") != table:
            return None
        data = {
            m.group("name"): _parse_value(m.group("type"), m.group("val"))
            for m in _COL_RE.finditer(match.group("cols"))
        }
        return Record(
            stream=stream,
            data=data,
            extracted_at=datetime.now(timezone.utc),
            record_key="",
            content_hash="",
            operation=_OP_MAP[match.group("op")],
        )

    def checkpoint(self) -> dict | None:
        if self._last_lsn is None:
            return None
        return {"lsn": self._last_lsn}

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
