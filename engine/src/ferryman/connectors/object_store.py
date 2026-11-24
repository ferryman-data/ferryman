import re
from collections.abc import Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

# What a folder of files and a Delta table need from an object store, shared by the file and Delta
# source (folder_source.py) and the Delta destination (delta_destination.py), whatever the store:
# Azure Blob Storage's client is blob._BlobService.


@dataclass(frozen=True)
class StoredFile:
    name: str
    modified: datetime
    size: int
    etag: str


class FileStore(Protocol):
    # A store's REST client, safe to share between threads. A container is the store's top level
    # (an Azure container); a name is a file's path in it. A refusal the run should retry raises a
    # ConnectionError, one it can't a PipelineConfigError.
    def probe(self, container: str | None) -> None: ...

    def containers(self) -> list[str]: ...

    def blobs(
        self, container: str, prefix: str, limit: int | None = None, ranges: int = 1
    ) -> tuple[list[StoredFile], datetime | None]: ...

    def level(self, container: str, prefix: str, limit: int) -> tuple[list[str], bool]: ...

    def has_blobs(self, container: str, prefix: str) -> bool: ...

    # The file's answer, its body unread: urllib3's response, which the reader hands back
    # (release_conn) or closes.
    def get(self, container: str, blob: StoredFile) -> Any: ...

    def get_range(self, container: str, blob: StoredFile, start: int, end: int) -> bytes: ...

    def properties(self, container: str, name: str) -> StoredFile | None: ...

    def delete(self, container: str, name: str) -> None: ...

    # The store's failures while a body is read, as the ConnectionError a run retries.
    def reaching(self) -> AbstractContextManager[None]: ...


# A Delta table is a folder holding this; the source and the destination both find tables by it.
_DELTA_LOG = "_delta_log/"


def _tables(names: Iterable[str]) -> set[str]:
    # The Delta tables among these paths: each folder holding a _delta_log, "" for the top.
    tables = set()
    for name in names:
        table, marker, _ = ("/" + name).partition("/" + _DELTA_LOG)
        if marker:
            tables.add(table.lstrip("/"))
    return tables


_ANSI = re.compile(r"\x1b\[[0-9;]*m")


_PREVIEW = "Preview of invalid data"


def _delta_reason(exc: Exception) -> str:
    # delta-rs's message is a chain of causes, one per colored "↳" line, ending with the store's
    # XML when the store refused; its Code and Message say it best, else the chain on one line. A
    # URL's query string (a SAS) is dropped, though delta-rs already redacts a signed URL. A row
    # failing the table's checks (NOT NULL, a constraint) comes with a preview of the rows, their
    # values in a table: everything from it is dropped, since the reason is stored on the run,
    # shown to anyone who can view runs, and its first line goes out in alerts (#172).
    text = _ANSI.sub("", str(exc))
    text, preview, _ = text.partition(_PREVIEW)
    if preview:
        text = text.rstrip() + " A row breaks a NOT NULL column or a constraint of the table; its values aren't shown."
    code = re.search(r"<Code>([^<]*)</Code>", text)
    message = re.search(r"<Message>([^<\n]*)", text)
    if code:
        return f"{code.group(1)}: {message.group(1)}" if message else code.group(1)
    causes = [" ".join(part.split()) for part in text.removeprefix("Kernel error -> ").split("↳")]
    chain = ": ".join(c for c in causes if c) or type(exc).__name__
    return re.sub(r"(https?://[^\s?]+)\?\S*", r"\1", chain)
