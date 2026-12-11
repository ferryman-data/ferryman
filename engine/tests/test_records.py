from datetime import datetime, timezone

from ferryman.enums import Operation
from ferryman.records import Record


def test_record_defaults_operation_none():
    r = Record(stream="s", data={"id": 1}, extracted_at=datetime.now(timezone.utc))
    assert r.operation is None


def test_record_carries_operation():
    r = Record(
        stream="s",
        data={"id": 1},
        extracted_at=datetime.now(timezone.utc),
        operation=Operation.DELETE,
    )
    assert r.operation is Operation.DELETE


def test_a_batch_counts_its_rows():
    import pyarrow as pa

    from ferryman.records import Batch

    batch = Batch("users", pa.table({"id": ["1", "2", None]}), datetime.now(timezone.utc), "postgres")

    assert batch.count == 3
