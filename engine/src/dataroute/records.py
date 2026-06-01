from dataclasses import dataclass
from datetime import datetime

from dataroute.enums import Operation


@dataclass
class Record:
    stream: str
    data: dict
    extracted_at: datetime
    operation: Operation | None = None
