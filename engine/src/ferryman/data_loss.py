# Columns a destination holds less of than the source has (#264), and who accepted each. A loss
# is a connectors.base.data_loss entry; an acknowledgement covers one exactly: the same column,
# kind, source and destination types, and whether it is in the key, since a cut key column can
# make two source rows one. Another type or a column joining the key is a loss to accept again.
from datetime import datetime

from ferryman.connectors.base import BaseDestination

_FIELDS = ("column", "kind", "from", "to", "key")


def _identity(entry: dict) -> tuple:
    return tuple(entry.get(f) for f in _FIELDS)


def found(
    destination: type[BaseDestination] | BaseDestination,
    columns: dict[str, str],
    key: list[str],
    against_table: list[dict] | None = None,
) -> list[dict]:
    # What the destination's types cut of these copied columns, and what it found against the
    # table as it is (SchemaChanges.data_loss), once each, in column order.
    out: dict[tuple, dict] = {}
    for entry in [*destination.lossy_columns(columns, key), *(against_table or [])]:
        out.setdefault(_identity(entry), {f: entry[f] for f in _FIELDS})
    order = list(columns)
    return sorted(out.values(), key=lambda e: order.index(e["column"]) if e["column"] in order else len(order))


def unacknowledged(losses: list[dict], acknowledged: list[dict] | None) -> list[dict]:
    accepted = {_identity(entry) for entry in acknowledged or []}
    return [entry for entry in losses if _identity(entry) not in accepted]


def same(left: list[dict] | None, right: list[dict] | None) -> bool:
    # Whether two lists name the same losses, in any order.
    return sorted(map(_identity, left or [])) == sorted(map(_identity, right or []))


def accepted(acknowledged: list[dict] | None, losses: list[dict], by: str, at: datetime) -> list[dict]:
    # The pipeline's acknowledgements with these losses added, each with who accepted it and when;
    # one already accepted keeps its first record.
    kept = list(acknowledged or [])
    known = {_identity(entry) for entry in kept}
    for entry in losses:
        if _identity(entry) not in known:
            kept.append({**{f: entry[f] for f in _FIELDS}, "by": by, "at": at.isoformat()})
            known.add(_identity(entry))
    return kept
