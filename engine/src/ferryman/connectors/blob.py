import os
import re
import threading
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, cast

from ferryman import cloud
from ferryman.connectors.endpoints import CONNECT_TIMEOUT_SECONDS, pinned_pool, proxied
from ferryman.errors import PipelineConfigError

# Azure Blob Storage, shared by the source and the destination: the REST client every listing,
# read and delete goes through, and how delta-rs, which makes its own connections, signs in.

# The account-key settings delta-rs takes from the environment, which it signs with ahead of a
# SAS: a worker carrying one would read every SAS connection's account with the deployment's key.
_ACCOUNT_KEY_ENV = ("azure_storage_account_key", "azure_storage_access_key", "azure_storage_master_key")
_API_VERSION = "2023-11-03"
# A request that couldn't connect, broke before its answer, or met Storage's busy or server
# errors is tried again, after 0, 2, 4, 8 and 16 seconds or Storage's Retry-After: one failure
# among thousands of files would otherwise fail the run and start it over.
_RETRIES = 5
_BACKOFF_SECONDS = 1
_RETRY_STATUSES = (408, 429, 500, 502, 503, 504)
# A cloud credential's token is renewed this long before it expires, so no request goes out on
# one about to run out; one whose expiry can't be read is renewed once it is this old.
_RENEW_BEFORE = timedelta(minutes=5)
_RENEW_UNREADABLE_AFTER = timedelta(minutes=45)
_RANGES_EACH = 8
_EMPTY_EACH = 32


class _Refused(ConnectionError):
    # Storage's refusal, retried like any connect failure: a SAS can expire, a role be granted.
    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class _Blob:
    name: str
    modified: datetime
    size: int
    etag: str


def _error_reason(body: bytes, status: int) -> str:
    # Storage answers with <Error><Code/><Message/></Error>; its message ends with request ids
    # and a time on new lines.
    try:
        root = ET.fromstring(body or b"<Error/>")
        code, message = root.findtext("Code"), root.findtext("Message")
    except ET.ParseError:
        code = message = None
    if message:
        return f"{code}: {message.splitlines()[0]}" if code else message.splitlines()[0]
    return code or f"HTTP {status}"


def _connection_pool(host: str, address: str, connections: int = 1):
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
    proxy_headers = urllib3.make_headers(proxy_basic_auth=proxy.auth) if proxy.auth else None
    manager = urllib3.ProxyManager(proxy._replace(auth=None).url, proxy_headers=proxy_headers, **pool_kw)
    return manager.connection_from_host(host, 443, scheme="https")


@contextmanager
def _reaching():
    # urllib3's failures as the ConnectionError a run retries. Only the cause is named: a
    # MaxRetryError's own text carries the request's URL, and with it the SAS.
    import urllib3

    try:
        yield
    except (urllib3.exceptions.HTTPError, OSError) as exc:
        cause = exc.reason if isinstance(exc, urllib3.exceptions.MaxRetryError) and exc.reason else exc
        raise ConnectionError(f"Could not reach Azure Storage: {cause}") from (
            None if isinstance(cause, urllib3.exceptions.MaxRetryError) else cause
        )


class _BlobService:
    # The Blob service's REST API over HTTPS, to the address check_endpoint passed. Signed in
    # with a bearer token, a SAS query string, or nothing (a container open to anonymous reads).
    # Safe to share between threads, up to `connections` requests at once.
    def __init__(
        self,
        account: str,
        address: str,
        *,
        sas: str | None,
        token: str | None,
        renew: Callable[[], str] | None = None,
        connections: int = 1,
    ):
        try:
            import urllib3  # noqa: F401
        except ImportError as exc:
            raise PipelineConfigError("Blob Storage needs the engine's azureblob extra (urllib3)") from exc
        self._host = f"{account}.blob.core.windows.net"
        self._sas = sas
        self._token = token
        # A cloud credential's token is made once, at connect, and Entra's last about an hour: a
        # read longer than that renewed nothing and was refused part way, failing the run.
        self._renew = renew if token else None
        self._renew_at = self._next_renewal()
        self._token_lock = threading.Lock()
        self._pool = _connection_pool(self._host, address, connections)

    def _next_renewal(self) -> datetime | None:
        if self._renew is None:
            return None
        expires = cloud.token_expiry(cast(str, self._token))
        return expires - _RENEW_BEFORE if expires else datetime.now(timezone.utc) + _RENEW_UNREADABLE_AFTER

    def _bearer(self, refused: str | None = None) -> str | None:
        # The token to send: a new one once the current one is near its end, or when Storage
        # refused `refused` and no other request has renewed it since.
        if self._renew is None:
            return self._token
        with self._token_lock:
            if (refused is not None and refused == self._token) or datetime.now(timezone.utc) >= cast(
                datetime, self._renew_at
            ):
                self._token = self._renew()
                self._renew_at = self._next_renewal()
            return self._token

    def request(self, path: str, query: dict, headers: dict | None = None, method: str = "GET"):
        # The response, its body unread: the caller reads it and hands the connection back
        # (_fetch, _Body).
        qs = urllib.parse.urlencode(query)
        if self._sas:
            qs = f"{qs}&{self._sas}" if qs else self._sas
        url = f"/{urllib.parse.quote(path)}" + (f"?{qs}" if qs else "")
        token = self._bearer()
        response = self._send(method, url, headers, token)
        if response.status == 401 and self._renew is not None:
            # A token Storage no longer takes (expired early, or a clock behind): one new one,
            # one more try. A refusal of the new one is the run's failure.
            self._discard(response)
            response = self._send(method, url, headers, self._bearer(refused=token))
        if response.status < 300:
            return response
        body = self._discard(response)
        # A HEAD's refusal has no body: its code is only in x-ms-error-code.
        reason = (
            _error_reason(body, response.status)
            if body
            else (response.headers.get("x-ms-error-code") or f"HTTP {response.status}")
        )
        if response.status == 404 and reason.startswith("ContainerNotFound"):
            raise PipelineConfigError(f"Azure Storage has no container {path.split('/')[0]!r}")
        if response.status == 412:
            raise ConnectionError("A file changed while it was read; the next try reads it again")
        raise _Refused(f"Azure Storage refused the request: {reason}", response.status)

    def _send(self, method: str, url: str, headers: dict | None, token: str | None):
        all_headers = {"Host": self._host, "x-ms-version": _API_VERSION, **(headers or {})}
        if token:
            all_headers["Authorization"] = f"Bearer {token}"
        with _reaching():
            # decode_content off: a blob's bytes as stored, whatever Content-Encoding it was given.
            return self._pool.urlopen(
                method,
                url,
                headers=all_headers,
                preload_content=False,
                decode_content=False,
                redirect=False,
            )

    @staticmethod
    def _discard(response) -> bytes:
        # A refusal's body, read so its connection can carry the next request.
        with _reaching():
            body = response.read()
        response.release_conn()
        return body

    def _fetch(self, path: str, query: dict, headers: dict | None = None):
        # A whole answer, its connection handed back for the next request.
        response = self.request(path, query, headers)
        try:
            with _reaching():
                return response.read(), response.headers
        finally:
            response.release_conn()

    def _pages(self, path: str, query: dict, item: str) -> Iterator[tuple[ET.Element, str | None]]:
        marker = None
        while True:
            body, headers = self._fetch(path, {**query, **({"marker": marker} if marker else {})})
            date_header = headers.get("Date")
            root = ET.fromstring(body)
            for element in root.iter(item):
                yield element, date_header
            marker = root.findtext("NextMarker")
            if not marker:
                return

    def containers(self) -> list[str]:
        return [cast(str, e.findtext("Name")) for e, _ in self._pages("", {"comp": "list"}, "Container")]

    def probe(self, container: str | None) -> None:
        query = (
            {"restype": "container", "comp": "list", "maxresults": "1"}
            if container
            else {"comp": "list", "maxresults": "1"}
        )
        self._fetch(container or "", query)

    def blobs(
        self,
        container: str,
        prefix: str,
        limit: int | None = None,
        ranges: int = 1,
    ) -> tuple[list[_Blob], datetime | None]:
        # Every blob under the prefix by name, or the first `limit` of them, and the server's time
        # when the listing began. With ranges, up to that many parts of the names are listed at
        # once (_RangeListing): one after another, a folder of 465,000 files took 4.5 minutes.
        query = {"restype": "container", "comp": "list", "prefix": prefix, "maxresults": "5000"}
        if ranges > 1 and limit is None:
            return _RangeListing(self, container, query, ranges).run()
        out, started = [], None
        for element, date_header in self._pages(container, query, "Blob"):
            if started is None and date_header:
                started = parsedate_to_datetime(date_header)
            out.append(_blob_of(element))
            if limit is not None and len(out) >= limit:
                break
        return out, started

    def level(self, container: str, prefix: str, limit: int) -> tuple[list[str], bool]:
        # One level of a container: the folders whose names start with `prefix` and hold no
        # further slash, without listing what they hold (List Blobs with a delimiter). The
        # level's own blobs come back among them, so it stops after `limit` of both; True when
        # cut there.
        query = {"restype": "container", "comp": "list", "prefix": prefix, "delimiter": "/"}
        folders: list[str] = []
        seen, marker = 0, None
        while True:
            # Each page asks only for what is left of the limit: Storage may answer with fewer
            # than asked, and a full page after that would pass it.
            left = str(min(limit - len(folders) - seen, 5000))
            body, _ = self._fetch(container, {**query, "maxresults": left, **({"marker": marker} if marker else {})})
            root = ET.fromstring(body)
            for element in root.iter("BlobPrefix"):
                # Exactly the one delimiter the listing added. A name with an empty segment
                # (a//b.csv, from a doubled slash in a path join) gives the folder "a//" under
                # "a/": stripped of every slash it was "a" again, its own child, opening onto
                # the same level without end. No stream names such a folder, so it is left out.
                folder = _name(element).removesuffix("/")
                if folder and not folder.endswith("/"):
                    folders.append(folder)
            seen += sum(1 for _ in root.iter("Blob"))
            marker = root.findtext("NextMarker")
            if not marker or len(folders) + seen >= limit:
                return folders, bool(marker)

    def page(self, container: str, query: dict) -> tuple[list[_Blob], str | None, str | None]:
        # One page of a listing: its blobs, the marker for the next (None at the end), the Date.
        body, headers = self._fetch(container, query)
        root = ET.fromstring(body)
        return [_blob_of(e) for e in root.iter("Blob")], root.findtext("NextMarker") or None, headers.get("Date")

    def has_blobs(self, container: str, prefix: str) -> bool:
        # One page of one blob: whether anything is under the prefix, without listing it.
        query = {"restype": "container", "comp": "list", "prefix": prefix, "maxresults": "1"}
        body, _ = self._fetch(container, query)
        return ET.fromstring(body).find(".//Blob") is not None

    def get(self, container: str, blob: _Blob):
        return self.request(f"{container}/{blob.name}", {}, self._unchanged(blob))

    def read(self, container: str, name: str) -> tuple[bytes, dict]:
        # A whole blob by name, and the answer's headers: the change feed's own files.
        return self._fetch(f"{container}/{name}", {})

    def properties(self, container: str, name: str) -> _Blob | None:
        # A blob as a listing gives it (Get Blob Properties): its Last-Modified, size and ETag
        # now. None once it is gone.
        try:
            response = self.request(f"{container}/{name}", {}, method="HEAD")
        except _Refused as exc:
            if exc.status == 404:
                return None
            raise
        headers = response.headers
        self._discard(response)
        return _Blob(
            name=name,
            modified=parsedate_to_datetime(headers["Last-Modified"]),
            size=int(headers.get("Content-Length") or 0),
            etag=headers.get("ETag") or "",
        )

    def get_range(self, container: str, blob: _Blob, start: int, end: int) -> bytes:
        body, _ = self._fetch(
            f"{container}/{blob.name}", {}, {**self._unchanged(blob), "x-ms-range": f"bytes={start}-{end}"}
        )
        return body

    def delete(self, container: str, name: str) -> None:
        # Gone already counts: a retried DELETE whose first answer was lost finds nothing.
        try:
            response = self.request(f"{container}/{name}", {}, method="DELETE")
        except _Refused as exc:
            if exc.status == 404:
                return
            raise
        with _reaching():
            response.read()
        response.release_conn()

    @staticmethod
    def _unchanged(blob: _Blob) -> dict:
        # If-Match: a file overwritten between the listing and the read fails, rather than
        # mixing two versions of it into one run.
        return {"If-Match": blob.etag if blob.etag.startswith('"') else f'"{blob.etag}"'} if blob.etag else {}


def _name(element: ET.Element) -> str:
    # From service version 2021-02-12, a name holding a character XML can't carry (U+FFFE,
    # U+FFFF) comes back percent-encoded, marked Encoded="true" (List Blobs reference); read as
    # sent, it named no blob.
    name = cast(ET.Element, element.find("Name"))
    text = name.text or ""
    return urllib.parse.unquote(text) if name.get("Encoded") == "true" else text


def _blob_of(element: ET.Element) -> _Blob:
    props = cast(ET.Element, element.find("Properties"))
    return _Blob(
        name=_name(element),
        modified=parsedate_to_datetime(cast(str, props.findtext("Last-Modified"))),
        size=int(props.findtext("Content-Length") or 0),
        etag=props.findtext("Etag") or "",
    )


@dataclass(eq=False)
class _Range:
    start: str | None
    marker: str | None = None
    first: str | None = None
    last: str | None = None
    started: bool = False
    done: bool = False
    pages_since_split: int = 0
    child: "_Range | None" = None
    names: set = field(default_factory=set)


class _RangeListing:
    # A listing in parts at once. Storage lists by name, a page of 5,000 at a time, each page's
    # marker naming the next, so one listing is a request after a request. List Blobs' startFrom
    # (version 2023-05-03) starts one anywhere: a range that has proved dense (it returned a full
    # page) is split at a name between its last and where the next range starts, and the new
    # range listed beside it.
    #
    # Gap-free whatever Storage's order: a range ends at the first name the next one returned,
    # matched exactly, never at a name compared with ours. A range that never meets that name
    # (deleted meanwhile) runs on to its own end, and the overlap is the same blobs twice, kept
    # once. A split point is a guess for balance only, from the characters seen in names so far.
    # At most _RANGES_EACH ranges with names per thread are made, and _EMPTY_EACH guesses that
    # found none: were Storage's order not ours, every range could run to the end, and the work,
    # bounded, would be that many listings.
    def __init__(self, service: "_BlobService", container: str, query: dict, ranges: int):
        self._service, self._container, self._query, self._ranges = service, container, query, ranges
        self._prefix = query["prefix"]
        self._parts = [_Range(start=None)]
        self._found: dict[str, _Blob] = {}
        self._alphabet: set[str] = set()
        self._started: datetime | None = None
        self._made = self._empty = 0

    def run(self) -> tuple[list[_Blob], datetime | None]:
        pool = ThreadPoolExecutor(self._ranges, thread_name_prefix="blob-list")
        pending: dict = {}
        try:
            pending[pool.submit(self._next_page, self._parts[0])] = self._parts[0]
            while pending:
                ready, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in ready:
                    part = pending.pop(future)
                    self._take(part, *future.result())
                for part in self._parts:
                    if not part.done and part.started and part not in pending.values():
                        pending[pool.submit(self._next_page, part)] = part
                while len(pending) < self._ranges and (new := self._split()) is not None:
                    pending[pool.submit(self._next_page, new)] = new
        finally:
            for future in pending:
                future.cancel()
            pool.shutdown(wait=True)
        return [self._found[name] for name in sorted(self._found)], self._started

    def _next_page(self, part: _Range):
        # A marker carries on from where the page before ended, so startFrom goes only with the
        # first; a marker handed back unchanged would list the same page for ever.
        query = dict(self._query)
        if part.marker:
            query["marker"] = part.marker
        elif part.start is not None:
            query["startFrom"] = part.start
        page = self._service.page(self._container, query)
        if part.marker and page[1] == part.marker:
            raise ConnectionError("Azure Storage listed the same page twice")
        return page

    def _take(self, part: _Range, blobs: list[_Blob], marker: str | None, date: str | None) -> None:
        if part is self._parts[0] and not part.started and date:
            self._started = parsedate_to_datetime(date)
        if not part.started:
            part.started = True
            part.first = blobs[0].name if blobs else None
            if part.first is None:
                self._empty += 1
        stop = self._stop_of(part)
        for blob in blobs:
            if blob.name == stop:
                part.done = True
                break
            part.names.add(blob.name)
            part.last = blob.name
            self._found.setdefault(blob.name, blob)
            self._alphabet.update(blob.name[len(self._prefix) :])
        part.marker = marker
        part.pages_since_split += 1
        if marker is None:
            part.done = True
        # The range before this one may already have passed this one's first name.
        for other in self._parts:
            if not other.done and other.started:
                stop = self._stop_of(other)
                if stop is not None and stop in other.names:
                    other.done = True

    def _stop_of(self, part: _Range) -> str | None:
        # The first name of the next range that has one; None while that is unknown or none has.
        for other in self._parts[self._parts.index(part) + 1 :]:
            if not other.started:
                return None
            if other.first is not None:
                return other.first
        return None

    def _upper_of(self, i: int) -> str | None:
        # Where the names after range i begin, as far as is known: the next range's first name,
        # or its start while that is unknown or when it came back empty. None: nothing after it.
        if i + 1 >= len(self._parts):
            return None
        after = self._parts[i + 1]
        return after.first if after.first is not None else after.start

    def _split(self) -> _Range | None:
        # A new range beside one that has proved dense (a page since its last split, or the range
        # split off it came back empty, so the next guess is nearer), between its last name and
        # where the names after it begin.
        if self._made - self._empty >= self._ranges * _RANGES_EACH or self._empty >= self._ranges * _EMPTY_EACH:
            return None
        for i, part in enumerate(self._parts):
            if part.done or part.marker is None or part.last is None:
                continue
            missed = part.child is not None and part.child.started and part.child.first is None
            if part.pages_since_split < 1 and not missed:
                continue
            upper = self._upper_of(i)
            if upper is not None and part.last >= upper:
                # Already past where the next range starts: it is about to meet that one's first.
                continue
            point = _between(part.last, upper, self._prefix, sorted(self._alphabet))
            if point is None:
                continue
            part.pages_since_split = 0
            part.child = _Range(start=point)
            self._parts.insert(i + 1, part.child)
            self._made += 1
            return part.child
        return None


_CLASSES = ("0123456789", "abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ")


def _between(low: str, high: str | None, prefix: str, alphabet: list[str]) -> str | None:
    # A name under the prefix after `low` and before `high` (or anywhere after, with none),
    # from the characters names have: a guess at where the names between are split evenly.
    if not alphabet:
        return None
    low, high = low[len(prefix) :], (high[len(prefix) :] if high is not None else None)
    out = ""
    for depth in range(len(low) + 1):
        below = low[depth] if depth < len(low) else None
        above = high[depth] if high is not None and depth < len(high) else None
        if high is not None and depth >= len(high):
            return None
        # Between two digits, a digit; between two letters, a letter: the names' own kind of character.
        kind = next((c for c in _CLASSES if below in c and (above is None or above in c)), None) if below else None
        within = [c for c in (kind or alphabet) if (below is None or c > below) and (above is None or c < above)]
        if within:
            return prefix + out + within[len(within) // 2]
        if below is None:
            return None
        if above is not None and below != above:
            high = None
        out += below
    return None


def parse_account(config: dict) -> str:
    # Checked here as well as in config_schema: /test connects a stored config without
    # re-validating it, and the name becomes the host every request goes to.
    account = str(config.get("account", ""))
    if not cloud.STORAGE_ACCOUNT.match(account):
        raise PipelineConfigError("account must be a storage account's name: 3 to 24 lowercase letters and digits")
    return account


def parse_sas(config: dict) -> str | None:
    sas = config.get("sas_token") or None
    if sas:
        # Pasted as a whole SAS URL, only its query string is the token.
        sas = sas.strip().rpartition("?")[2]
        if "sig=" not in sas:
            raise PipelineConfigError(
                "The SAS token must be a shared access signature's query string, from sv= to sig="
            )
    return sas


def delta_options(account: str, sas: str | None, token: str | None, what: str = "Delta reader") -> dict:
    # How delta-rs, which makes its own connections, signs in. The endpoint and use_emulator are
    # set so environment variables can't send it elsewhere. Without a credential it is
    # skip_signature: delta-rs would otherwise ask the cloud metadata address for one.
    options = {
        "account_name": account,
        "azure_storage_endpoint": f"https://{account}.blob.core.windows.net",
        "use_emulator": "false",
        "connect_timeout": f"{CONNECT_TIMEOUT_SECONDS}s",
    }
    if token:
        options["bearer_token"] = token
    elif sas:
        if any(name.lower() in _ACCOUNT_KEY_ENV for name in os.environ):
            raise PipelineConfigError(
                f"This deployment sets an Azure Storage account key in its environment, which the "
                f"{what} would sign in with instead of the connection's SAS; remove it"
            )
        options["sas_token"] = sas
    else:
        options["skip_signature"] = "true"
    return options


_ANSI = re.compile(r"\x1b\[[0-9;]*m")


_PREVIEW = "Preview of invalid data"


def _delta_reason(exc: Exception) -> str:
    # delta-rs's message is a chain of causes, one per colored "↳" line, ending with Storage's
    # XML when Storage refused; its Code and Message say it best, else the chain on one line. A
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


# A Delta table is a folder holding this; the source and the destination both find tables by it.
_DELTA_LOG = "_delta_log/"


def _tables(names) -> set[str]:
    # The Delta tables among these paths: each folder holding a _delta_log, "" for the top.
    tables = set()
    for name in names:
        table, marker, _ = ("/" + name).partition("/" + _DELTA_LOG)
        if marker:
            tables.add(table.lstrip("/"))
    return tables
