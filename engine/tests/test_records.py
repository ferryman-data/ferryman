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
