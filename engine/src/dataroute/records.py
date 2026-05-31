import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal

from dataroute.enums import Operation


@dataclass
class Record:
    stream: str
    data: dict
    extracted_at: datetime
    record_key: str
    content_hash: str
    operation: Operation | None = None


def normalize_value(v: object) -> object:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v) if v == int(v) else round(v, 10)
    if isinstance(v, Decimal):
        return str(v.normalize())
    if isinstance(v, datetime):
        if v.tzinfo is not None:
            return v.astimezone(timezone.utc).isoformat()
        return v.isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return v


def compute_record_key(data: dict, pk_columns: list[str]) -> str:
    canonical = {k: normalize_value(data[k]) for k in sorted(pk_columns)}
    return hashlib.sha256(
        json.dumps(canonical, sort_keys=True).encode()
    ).hexdigest()


def compute_content_hash(data: dict, pk_columns: list[str]) -> str:
    pk_set = set(pk_columns)
    non_pk = {
        k: normalize_value(v)
        for k, v in sorted(data.items())
        if k not in pk_set and v is not None
    }
    return hashlib.sha256(
        json.dumps(non_pk, sort_keys=True).encode()
    ).hexdigest()
