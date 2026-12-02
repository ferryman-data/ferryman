import hashlib
import json

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ferryman.connectors.validation import database_of, effective_source, effective_target
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline


def same_database(db: Session, dst, row: Connection) -> dict:
    # The organization's destination connections that write to the database row reaches, by id,
    # row included: matched by settings (validation.database_of), so a connection made per team,
    # or made again under another name, is the same place.
    here = database_of(dst, row.config)
    found = {row.id: row}
    if here is None:
        return found
    others = db.scalars(
        select(Connection)
        .where(
            Connection.tenant_id == row.tenant_id,
            Connection.connector == row.connector,
            Connection.is_destination.is_(True),
            Connection.id != row.id,
        )
        # Read afresh: after lock_database's wait, another connection may have just moved here.
        .execution_options(populate_existing=True)
    )
    found.update((c.id, c) for c in others if database_of(dst, c.config) == here)
    return found


def lock_database(db: Session, dst, row: Connection) -> None:
    # Held to the end of the transaction, before the check that a place is free: a pipeline
    # create locks only its own connections, and a connection edit only its own, so two requests
    # reaching one database through different connections each read "free" before either
    # committed, and both wrote one table (#267). Keyed on the organization and the database as
    # same_database matches it, so it serializes exactly the requests that check compares. An
    # advisory lock, not the other connections' rows: taken after one's own row, those deadlock.
    # (No-op on SQLite, which the API tests use; real on Postgres.)
    here = database_of(dst, row.config)
    if here is None or db.get_bind().dialect.name != "postgresql":
        return
    digest = hashlib.sha256(json.dumps([str(row.tenant_id), *here]).encode()).digest()
    db.execute(select(func.pg_advisory_xact_lock(int.from_bytes(digest[:8], "big", signed=True))))


def targets_on(db: Session, dst, row: Connection) -> list[tuple]:
    # (pipeline id, name, connection, namespace, table) for every pipeline writing the database
    # row reaches, each place worked out from its own connection, as the executor would.
    connections = same_database(db, dst, row)
    rows = db.execute(
        select(Pipeline.id, Pipeline.name, Pipeline.destination_config_id, Pipeline.stream, Pipeline.target_config)
        .where(Pipeline.tenant_id == row.tenant_id, Pipeline.destination_config_id.in_(connections))
        .order_by(Pipeline.name)
    )
    return [
        (pid, name, connections[cid], *effective_target(dst, connections[cid].config, target, stream))
        for pid, name, cid, stream, target in rows
    ]


def same_name(connector, a: str | None, b: str | None) -> bool:
    # Two names in one database, compared as that database compares them (names_ignore_case).
    # Folding where the database wouldn't only refuses a place.
    if connector.names_ignore_case and a is not None and b is not None:
        return a.lower() == b.lower()
    return a == b


def same_place(connector, a: tuple, b: tuple) -> bool:
    # Two (namespace, table) places in one database, each name compared as by same_name.
    return len(a) == len(b) and all(same_name(connector, x, y) for x, y in zip(a, b))


def target_label(namespace: str | None, table: str) -> str:
    return table if namespace is None else f"{namespace}.{table}"


def others_writing(
    db: Session, dst, dst_row: Connection, namespace: str | None, table: str, exclude_id=None
) -> list[str]:
    # Pipelines of this tenant writing the same place in the database dst_row reaches, through
    # it or another connection to that database (named, then). A place is the effective
    # namespace and table, so a pipeline with no target_config (the connection's namespace, the
    # stream's name) is compared by what it actually writes.
    return [
        name if conn.id == dst_row.id else f"{name} (through {conn.name})"
        for pid, name, conn, *place in targets_on(db, dst, dst_row)
        if pid != exclude_id and same_place(dst, tuple(place), (namespace, table))
    ]


def assert_not_its_source(
    src, src_row: Connection, dst, dst_row: Connection, read_config, target_config, stream: str
) -> None:
    # A pipeline may read and write one database, through one connection that is both or two
    # that reach it, and by default the target is the source's namespace and the stream's name:
    # the table it reads, which a run would alter and rewrite (under REPLACE, with only what it
    # just read).
    if src_row.id != dst_row.id and (
        database_of(dst, dst_row.config) is None or database_of(src, src_row.config) != database_of(dst, dst_row.config)
    ):
        return
    place = effective_target(dst, dst_row.config, target_config, stream)
    if same_place(dst, effective_source(src, src_row.config, read_config, stream), place):
        raise HTTPException(
            status_code=400,
            detail=(
                f"{target_label(*place)} is the table this pipeline reads. Choose another table "
                f"or {dst.namespace_label.lower() or 'namespace'}."
            ),
        )


def moved(db: Session, row: Connection, old_config: dict, new_config: dict, connectors: dict) -> list[tuple]:
    # The pipelines on row that a change of its settings from old_config to new_config moves,
    # each with the ends it moves ("source", "destination"): to another database, or by the
    # connection's own default, to another namespace. A password changes no place.
    out = []
    pipelines = db.scalars(
        select(Pipeline)
        .where(
            Pipeline.tenant_id == row.tenant_id,
            or_(Pipeline.source_config_id == row.id, Pipeline.destination_config_id == row.id),
        )
        .order_by(Pipeline.name)
    )
    for p in pipelines:
        ends = []
        src, dst = connectors.get("source"), connectors.get("destination")
        if p.source_config_id == row.id and src is not None:
            reads = [
                (database_of(src, config, exact=True), effective_source(src, config, p.read_config, p.stream))
                for config in (old_config, new_config)
            ]
            if reads[0] != reads[1]:
                ends.append("source")
        if p.destination_config_id == row.id and dst is not None:
            writes = [
                (database_of(dst, config, exact=True), effective_target(dst, config, p.target_config, p.stream))
                for config in (old_config, new_config)
            ]
            if writes[0] != writes[1]:
                ends.append("destination")
        if ends:
            out.append((p, ends))
    return out
