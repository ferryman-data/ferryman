import re
import urllib.parse
import urllib.request
from collections.abc import Iterable
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from ferryman.connectors.endpoints import CONNECT_TIMEOUT_SECONDS, pinned_pool, proxied

# What a folder of files and a Delta table need from an object store, shared by the file and Delta
# source (folder_source.py) and the Delta destination (delta_destination.py), whatever the store:
# Azure Blob Storage's client is blob._BlobService.


@dataclass(frozen=True)
class StoredFile:
    name: str
    modified: datetime
    size: int
    etag: str
    # Written to by appending, which Azure's change feed doesn't record.
    appends: bool = False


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


# A request that couldn't connect, broke before its answer, or met the store's busy or server
# errors is tried again, after 0, 2, 4, 8 and 16 seconds or its Retry-After: one failure
# among thousands of files would otherwise fail the run and start it over.
_RETRIES = 5
_BACKOFF_SECONDS = 1
_RETRY_STATUSES = (408, 429, 500, 502, 503, 504)


def connection_pool(host: str, address: str, connections: int = 1):
    # Connections kept open from request to request, one for each request in flight at once: a
    # new one for every file is a TLS handshake each, and thousands of connects in a row stalled
    # one past its timeout (measured from a worker in Docker). urllib3 retries as _RETRIES says,
    # and never follows a redirect, which would go somewhere check_endpoint never saw.
    import urllib3

    retry = urllib3.Retry(
        total=_RETRIES,
        connect=_RETRIES,
        read=_RETRIES,
        status=_RETRIES,
        other=_RETRIES,
        backoff_factor=_BACKOFF_SECONDS,
        status_forcelist=_RETRY_STATUSES,
        allowed_methods=frozenset({"GET", "HEAD", "DELETE"}),
        respect_retry_after_header=True,
        raise_on_status=False,
        redirect=False,
    )
    pool_kw: dict[str, Any] = {
        "retries": retry,
        "timeout": urllib3.Timeout(connect=CONNECT_TIMEOUT_SECONDS, read=CONNECT_TIMEOUT_SECONDS),
        "maxsize": connections,
    }
    if not proxied(host):
        return pinned_pool(host, address, **pool_kw)
    # Through an egress proxy, which resolves the name itself: a tunnel to it.
    proxy = urllib3.util.parse_url(urllib.request.getproxies()["https"])
    proxy_headers = urllib3.make_headers(proxy_basic_auth=urllib.parse.unquote(proxy.auth)) if proxy.auth else None
    manager = urllib3.ProxyManager(proxy._replace(auth=None).url, proxy_headers=proxy_headers, **pool_kw)
    return manager.connection_from_host(host, 443, scheme="https")


@contextmanager
def reaching(store: str):
    # urllib3's failures as the ConnectionError a run retries. Only the cause is named: a
    # MaxRetryError's own text carries the request's URL, and with it the SAS.
    import urllib3

    try:
        yield
    except (urllib3.exceptions.HTTPError, OSError) as exc:
        cause = exc.reason if isinstance(exc, urllib3.exceptions.MaxRetryError) and exc.reason else exc
        raise ConnectionError(f"Could not reach {store}: {cause}") from (
            None if isinstance(cause, urllib3.exceptions.MaxRetryError) else cause
        )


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
# What delta-rs says of a request the store failed or never answered, whichever error it raises it as.
_STORE_FAILED = re.compile(r"Generic (?:MicrosoftAzure|S3) error|Error performing (?:GET|HEAD|PUT|POST|DELETE) ")


def _store_failed(exc: Exception) -> bool:
    # A DeltaError is about the table, which a retry doesn't change, unless the store went away
    # part way through a read, a merge or a commit: delta-rs raises that as a DeltaError too.
    return _STORE_FAILED.search(str(exc)) is not None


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
