import hashlib
import re
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal, localcontext
from typing import Any

from ferryman.errors import PipelineConfigError

_FLUSH_AT = 10_000
_FRACTION = re.compile(r"\.(\d+)")


def _text(value: Any) -> str:
    # One text for every form a key value arrives in that the destination would store as one
    # key: a number however it is scaled, an instant whatever its offset. Anything else is its
    # own text, so two values that only look alike to a collation are told apart here: this
    # finds the rows a source returned twice, not every pair a destination would fold.
    exact = getattr(value, "text", None)
    if isinstance(exact, str):
        if isinstance(value, datetime) and value.tzinfo is not None:
            # An instant with digits past Python's six (datetimeoffset(7)): in UTC like any other,
            # with the digits the value was cut of, so two offsets of one instant are one key.
            fraction = _FRACTION.search(exact)
            rest = fraction.group(1)[6:].rstrip("0") if fraction else ""
            return f"d:{value.astimezone(timezone.utc).isoformat()}{'+' + rest if rest else ''}"
        return f"t:{exact}"
    if isinstance(value, bool):
        return f"b:{value}"
    if isinstance(value, int | Decimal):
        number = Decimal(value)
        if not number.is_finite():
            return f"n:{number}"
        if not number:
            return "n:0"
        # Every digit kept: normalize() rounds to the context's precision, 28 digits unless
        # told, and a numeric(38) key past that would read as a key already seen.
        with localcontext() as exactly:
            exactly.prec = max(len(number.as_tuple().digits), 1)
            return f"n:{number.normalize():f}"
    if isinstance(value, float) and value == 0:
        # 0.0 and -0.0 are one key to every destination.
        return "float:0.0"
    if isinstance(value, datetime) and value.tzinfo is not None:
        return f"d:{value.astimezone(timezone.utc).isoformat()}"
    if isinstance(value, bytes | bytearray | memoryview):
        return f"x:{bytes(value).hex()}"
    if isinstance(value, list | tuple):
        # An array (PostgreSQL's numeric[]): each element as it would be alone, with its length
        # before it, so [1.0] is [1.00] and no two arrays run together into one text.
        parts = [_text(element) if element is not None else "" for element in value]
        return f"a{len(parts)}:" + "".join(f"{'-' if e is None else len(p)}:{p}" for e, p in zip(value, parts))
    return f"{type(value).__name__}:{value}"


class SeenKeys:
    # The keys one run has read, for a pipeline whose key nobody could prove unique (#580): a
    # second row with a key already read, or a row with no value in a key column, ends the run
    # CONFIG_ERROR before anything is merged, since the write would keep one of the rows and say
    # nothing. Each key is kept as a 16-byte digest in a private SQLite database in a temporary
    # file, gone when it is closed, so a large table costs disk and not the worker's memory.

    def __init__(self, stream: str, key_columns: list[str]) -> None:
        self._stream = stream
        self._key = list(key_columns)
        self._db = sqlite3.connect("")
        self._db.execute("CREATE TABLE seen (key BLOB PRIMARY KEY) WITHOUT ROWID")
        self._pending: list[tuple[bytes]] = []

    def add(self, data: dict) -> None:
        digest = hashlib.blake2b(digest_size=16)
        for column in self._key:
            value = data.get(column)
            if value is None:
                # Never the row: a message is an alert's headline.
                raise PipelineConfigError(
                    f"A row of {self._stream} has no value in the key column {column}. A key column can't be "
                    f"NULL: choose key columns that always have a value."
                )
            text = _text(value).encode("utf-8", "surrogatepass")
            digest.update(len(text).to_bytes(8, "big"))
            digest.update(text)
        self._pending.append((digest.digest(),))
        if len(self._pending) >= _FLUSH_AT:
            self.flush()

    def flush(self) -> None:
        pending, self._pending = self._pending, []
        try:
            self._db.executemany("INSERT INTO seen VALUES (?)", pending)
        except sqlite3.IntegrityError:
            raise PipelineConfigError(
                f"Two rows of {self._stream} have the same key ({', '.join(self._key)}), which the source "
                f"doesn't declare unique. Writing them would keep only one, so nothing was written. Choose "
                f"key columns that identify one row."
            ) from None

    def close(self) -> None:
        self._db.close()
