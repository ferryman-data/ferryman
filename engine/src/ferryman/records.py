from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ferryman.enums import Operation


@dataclass
class Record:
    stream: str
    data: dict
    extracted_at: datetime
    operation: Operation | None = None


@dataclass
class Batch:
    # Rows of a full read handed over together, in the source's order: `rows` is a pyarrow Table
    # of the columns asked for, every one a string column holding each value as the source's own
    # server writes it (BaseSource.batch_text names whose text it is), null where the value is
    # NULL. Never a value of Python's or of Arrow's: nothing between the two servers reads one,
    # so nothing between them can round, cut or respell it. One time for them all.
    stream: str
    rows: Any
    extracted_at: datetime
    # Whose text the rows hold: the source's batch_text, by which a destination picks how it
    # reads each column.
    text: str

    @property
    def count(self) -> int:
        return int(self.rows.num_rows)
