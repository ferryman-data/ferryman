import uuid
from abc import abstractmethod

from ferryman.connectors.base import FIRST_SEEN_AT, RUN_ID, BaseDestination
from ferryman.enums import DeleteStrategy


class WarehouseDestination(BaseDestination):
    # A destination that stages a run's rows as text in the database it writes, converts them
    # into a table of one row per key (`l`, the latest), and writes the final table (`f`) from
    # that with statements built as text: SQL Server and Snowflake. Each statement is its
    # database's own and stays in its destination; here is only what the two word alike. The
    # rules every destination shares, Postgres and Delta too (which writes remove rows, the
    # refusals, a rebuild's marks, how a write is counted), are functions in connectors/base.py.

    @staticmethod
    @abstractmethod
    def _quote(name: str, /) -> str: ...

    @abstractmethod
    def _run_literal(self, run_id: uuid.UUID) -> str: ...

    def _match(self, pk, left: str = "f", right: str = "l") -> str:
        return " AND ".join(f"{left}.{self._quote(c)} = {right}.{self._quote(c)}" for c in pk)

    def _lineage(self) -> list[tuple[str, str, bool]]:
        # The lineage columns this pipeline writes (#451), by their names in the table, each with
        # what an insert gives it (from the latest rows' `l`) and whether an update rewrites it:
        # `_run_id` wherever `_extracted_at` is written; `_first_seen_at` once, on insert, never
        # again. The run id is the control plane's uuid, checked as one before it is put in the
        # statement.
        out = []
        if RUN_ID in self.curated_columns:
            run = "NULL" if self.run_id is None else self._run_literal(uuid.UUID(self.run_id))
            out.append((self.curated_name(RUN_ID), run, True))
        if FIRST_SEEN_AT in self.curated_columns:
            out.append((self.curated_name(FIRST_SEEN_AT), "l._dr_ts", False))
        return out

    def _lineage_insert(self) -> tuple[str, str]:
        # The lineage columns an insert names, and their values: each starting with a comma.
        lineage = self._lineage()
        return "".join(f", {self._quote(n)}" for n, _, _ in lineage), "".join(f", {v}" for _, v, _ in lineage)

    @staticmethod
    def _change_filter(delete_strategy: DeleteStrategy, truncated_at: int | None) -> str:
        # Which staged events a change batch applies. A source TRUNCATE empties the table at that
        # point in the stream, so under a strategy that deletes only what came after the last one
        # (`truncated_at`, its _dr_seq) is applied; under IGNORE no delete is.
        conditions = ["(_dr_operation IS NULL OR _dr_operation <> 'TRUNCATE')"]
        if delete_strategy in (DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE):
            if truncated_at is not None:
                conditions.append(f"_dr_seq > {int(truncated_at)}")
        else:
            conditions.append("(_dr_operation IS NULL OR _dr_operation <> 'DELETE')")
        return " AND ".join(conditions)

    def _refill_clauses(self, refill, data_cols, pk) -> tuple[str, str] | None:
        # A rebuilt column is filled only where it is NULL: what an UPDATE of `f` from `l` sets,
        # and the rows it is for. None when no column is left to fill.
        fill = [c for c in refill if c in data_cols and c not in pk]
        if not fill:
            return None
        q = self._quote
        return (
            ", ".join(f"{q(c)} = COALESCE(f.{q(c)}, l.{q(c)})" for c in fill),
            " OR ".join(f"(f.{q(c)} IS NULL AND l.{q(c)} IS NOT NULL)" for c in fill),
        )
