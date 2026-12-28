import base64
import functools
import json
import queue
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, cast

from ferryman import cloud
from ferryman.connectors.base import BaseSource, ChangeRead, JsonText, Read, SourceSchema
from ferryman.connectors.endpoints import CONNECT_TIMEOUT_SECONDS, check_endpoint
from ferryman.connectors.json_values import HALF_CHARACTER, _fit, _json_text, _json_type, _kind, _wider
from ferryman.enums import DiscoveryMode, Operation, ReadStrategy
from ferryman.errors import PipelineConfigError
from ferryman.records import Record

# A document's id is unique only within its logical partition, so every row carries its partition
# key's values too, and the two are the key. Its last-modified time, _ts, is what an INCREMENTAL
# read follows.
PARTITION_KEY_COLUMN = "_partition_key"
ID_COLUMN = "id"
MODIFIED_COLUMN = "_ts"
PAYLOAD_COLUMN = "payload"
_KEYED = {PARTITION_KEY_COLUMN: "text", ID_COLUMN: "text", MODIFIED_COLUMN: "bigint"}
# Cosmos DB's own bookkeeping on every document, never copied.
_SYSTEM = frozenset({"_rid", "_self", "_etag", "_attachments"})
_SAMPLE_DOCUMENTS = 1000
# Documents asked for in one request, unless the pipeline says fewer (read_schema's page_size): a
# request's charge, and what the worker holds of it, grow with the page.
_DEFAULT_PAGE_SIZE = 1000
_MAX_PAGE_SIZE = 1000
_CHARGE_HEADER = "x-ms-request-charge"
# A CDC read's ranges fetched from at once, unless the pipeline says otherwise (read_schema's
# feed_readers): the request units drawn each second grow with it, the total doesn't.
_DEFAULT_FEED_READERS = 4
_MAX_FEED_READERS = 16
# The most documents a pipeline can ask one CDC run to read (read_schema's documents_per_run).
_MAX_DOCUMENTS_PER_RUN = 2**31 - 1
# A partition key path a document doesn't have, in _partition_key: a key's value is never an object.
_ABSENT: dict = {}
# An INCREMENTAL run reads only documents changed this long before the server's time when it starts
# (see extract): a guess at how far apart the clocks stamping _ts may be, never measured. A larger
# one only leaves the newest changes to the next run.
_SETTLE_SECONDS = 60
# A CDC run reads the container's change feed in latest version mode: each document as it now is,
# in the order it last changed within its partition, and never a delete. Its place is a list of
# the SDK's continuation tokens, one for each of the feed ranges the first read found, each taken
# at the end of a page. A token names the keys it covers and is never taken apart or built: a
# range split since is the SDK's to follow inside its token, so the list always covers the container.
# A range a capped run never got to has no token yet: its place is the feed range itself, as
# read_feed_ranges gave it, which is read from the beginning.
_FEED_START = "Beginning"
# What the feed adds to each document it gives, which a query's doesn't have.
_FEED_ONLY = "_lsn"
_USAGE_HEADER = "x-ms-resource-usage"
_RENEW_BEFORE = timedelta(minutes=5)
_UNREADABLE_EXPIRY = timedelta(minutes=45)


def _client(url: str, credential):
    # The SDK makes its own connections, by the account's name: the documented exception to
    # connecting to the address check_endpoint passed, as for SQL Server. Endpoint discovery off
    # keeps every request on that one host, never a regional one the account lists.
    from azure.cosmos import CosmosClient  # lazy: the azurecosmos extra

    return CosmosClient(url, credential, enable_endpoint_discovery=False, connection_timeout=CONNECT_TIMEOUT_SECONDS)


# The sub-statuses of a 404 that says nothing of the container's being there: a replica behind the
# session the read is in, and a container still being made.
_PASSING_404 = (1002, 1013)


@contextmanager
def _requests(what: str):
    from azure.cosmos.exceptions import CosmosHttpResponseError

    try:
        yield
    except CosmosHttpResponseError as exc:
        lines = str(exc.http_error_message or "").strip().splitlines()
        reason = lines[0][:200] if lines else ""
        if exc.status_code == 404 and exc.sub_status not in _PASSING_404:
            raise PipelineConfigError(f"{what} wasn't found in the Azure Cosmos DB account") from None
        # A refusal is retried, as Blob Storage's: a key can be rotated back, a role granted.
        raise ConnectionError(f"Azure Cosmos DB refused {what}: HTTP {exc.status_code} {reason}".rstrip()) from None


class _Token:
    # A cloud credential's token, in the SDK's TokenCredential shape. The SDK asks again shortly
    # before the expiry given here; a fresh one comes from renew_cloud_token five minutes before
    # the token's exp, or every 45 minutes when it can't be read, as Blob Storage's.
    def __init__(self, token: str, renew) -> None:
        self._token, self._renew = token, renew
        self._expires = _expiry(token)

    def get_token(self, *scopes, **kwargs):
        from azure.core.credentials import AccessToken

        if self._renew is not None and self._expires - datetime.now(timezone.utc) < _RENEW_BEFORE:
            self._token = self._renew()
            self._expires = _expiry(self._token)
        return AccessToken(self._token, int(self._expires.timestamp()))


def _expiry(token: str) -> datetime:
    return cloud.token_expiry(token) or datetime.now(timezone.utc) + _UNREADABLE_EXPIRY


def _segments(path: str) -> list[str]:
    # The SDK's own parser, the one it reads a document's partition key with: a segment quoted in
    # " or ' may hold a slash (/"region/name"), which splitting on / took apart.
    from azure.cosmos._base import ParsePaths  # lazy: the azurecosmos extra

    try:
        return ParsePaths([path])
    except ValueError:
        raise PipelineConfigError(f"The container's partition key path {path!r} can't be read") from None


def _decimals(value):
    # The SDK parses numbers as floats. Cosmos DB holds a number as a double, so the float is the
    # number stored; its shortest decimal form keeps it exact in the jsonb and numeric values
    # json_values writes, as a JSON file's numbers are.
    if isinstance(value, float):
        return Decimal(repr(value))
    if isinstance(value, dict):
        return {k: _decimals(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_decimals(v) for v in value]
    return value


def _partition_key(document: dict, paths: list[list[str]]) -> str:
    # From the document as the SDK parsed it, and by json.dumps, which writes U+0000 as \u0000:
    # json_values drops it, which would make "a\u0000b" and "ab" one key.
    values = []
    for segments in paths:
        value = document
        for segment in segments:
            if not isinstance(value, dict) or segment not in value:
                value = _ABSENT
                break
            value = value[segment]
        values.append(value)
    return json.dumps(values, separators=(",", ":"), ensure_ascii=False)


class AzureCosmosSource(BaseSource):
    name = "azurecosmos"
    display_name = "Azure Cosmos DB"
    supported_strategies = [ReadStrategy.FULL_LOAD, ReadStrategy.INCREMENTAL, ReadStrategy.CDC]
    change_read_deletes = False
    database_settings = {"account": None}
    namespace_key = "database"
    namespace_label = "Database"
    namespace_separator = "/"
    cloud_database = cloud.AZURE_COSMOS
    cloud_replaces = ("key",)
    cloud_needs = {
        cloud.AZURE: (
            "The app needs a Cosmos DB data-plane role on the account, such as Cosmos DB Built-in Data "
            "Reader, assigned with az cosmosdb sql role assignment create: the portal's Access control "
            "roles don't read documents."
        ),
    }
    config_schema = {
        "type": "object",
        "properties": {
            "account": {
                "type": "string",
                "title": "Account",
                "pattern": cloud.COSMOS_ACCOUNT.pattern,
                "examples": ["contoso-orders"],
                "description": "The Azure Cosmos DB account's name: documents are read from <name>.documents.azure.com.",
            },
            "database": {
                "type": "string",
                "title": "Database",
                "examples": ["sales"],
                "description": "The database to read containers from. Leave blank to choose one per pipeline.",
            },
            "key": {
                "type": "string",
                "title": "Account key",
                "x-secret": True,
                "description": (
                    "The account's read-only key (Keys, Read-only Keys, Primary key); a read-write key works "
                    "too. Stored encrypted; never returned."
                ),
                "x-width": "full",
            },
        },
        "required": ["account"],
        "additionalProperties": False,
    }
    read_schema = {
        "type": "object",
        "properties": {
            "json_columns": {
                "type": "string",
                "title": "Columns",
                "enum": ["fields", "payload"],
                "x-enum-titles": {"fields": "One per property", "payload": f"The whole document, as {PAYLOAD_COLUMN}"},
                "default": "fields",
                "description": (
                    f"A column for each of the documents' top-level properties, typed from the container's "
                    f"newest {_SAMPLE_DOCUMENTS} documents; or each document whole in one jsonb column, "
                    f"{PAYLOAD_COLUMN}, whatever properties it has."
                ),
            },
            "page_size": {
                "type": "integer",
                "title": "Documents per request",
                "minimum": 1,
                "maximum": _MAX_PAGE_SIZE,
                "default": _DEFAULT_PAGE_SIZE,
                "description": (
                    "The most documents one request reads. A request is charged for the documents it "
                    "returns, so fewer makes each request cheaper and the read slower: lower it for a "
                    "container of large documents, or one with little throughput to spare."
                ),
                "x-editable": True,
            },
            "feed_readers": {
                "type": "integer",
                "title": "Ranges read at once",
                "minimum": 1,
                "maximum": _MAX_FEED_READERS,
                "default": _DEFAULT_FEED_READERS,
                "description": (
                    "How many of the container's physical partitions a CDC read fetches from at once. "
                    "More reads a large container sooner and draws more request units a second; the "
                    "total is the same. Lower it for a container with little throughput to spare."
                ),
                "x-editable": True,
            },
            "documents_per_run": {
                "type": "integer",
                "title": "Documents per run",
                # 0 is no limit: an edit keeps a setting it leaves out, so a limit is taken off by
                # writing 0, never by clearing the box.
                "minimum": 0,
                "maximum": _MAX_DOCUMENTS_PER_RUN,
                "description": (
                    "The most documents one CDC run reads. A run stops at the end of the requests "
                    "that reach it, so it can read a little more. The next run starts at once where "
                    "it stopped, until one reaches the feed's end. Blank is no limit on a new pipeline; "
                    "on one that has a limit, blank keeps it and 0 takes it off."
                ),
                "x-editable": True,
            },
        },
        "additionalProperties": False,
    }
    # A CDC read may stop at documents_per_run, and the next run carries on from its places.
    reads_in_parts = True

    def __init__(self, **settings) -> None:
        super().__init__(**settings)
        self._client: Any = None
        self._url: str = cast(str, None)
        self._credential: Any = None
        self._charge_lock = threading.Lock()
        self._database: str | None = None
        self._paths: dict[str, list[list[str]]] = {}
        self._rids: dict[str, str | None] = {}
        self._stats: dict | None = None
        self._charge = 0.0
        self._place: dict | None = None
        self._resume: dict | None = None
        self._full_snapshot = False
        self._schemas: dict[str, SourceSchema] = {}
        self._canceled = False

    def connect(self, config: dict) -> None:
        # Checked here as well as in config_schema: /test connects a stored config without
        # re-validating it, and the name becomes the host every request goes to.
        account = config.get("account")
        if not isinstance(account, str) or not cloud.COSMOS_ACCOUNT.fullmatch(account):
            raise PipelineConfigError(
                "The account must be a Cosmos DB account's name: 3 to 44 lowercase letters, digits and hyphens"
            )
        host = f"{account}.documents.azure.com"
        check_endpoint(host, 443, https=True)
        if self.cloud_token is not None:
            credential = _Token(self.cloud_token, self.renew_cloud_token)
        elif config.get("key"):
            credential = config["key"]
        else:
            raise PipelineConfigError("Give the account key, or sign in with a cloud credential")
        self._database = config.get("database") or None
        # The client reads the account as it is made, so a wrong key or role fails here.
        with _requests("signing in to the account"):
            try:
                self._client = _client(f"https://{host}:443/", credential)
                self._url, self._credential = f"https://{host}:443/", credential
            except ValueError:
                # The SDK decodes the key as base64 to sign with it.
                raise PipelineConfigError("The account key isn't a Cosmos DB key") from None
        # And a database that isn't there fails the connection's Test.
        if self._database:
            with _requests(f"the database {self._database}"):
                self._client.get_database_client(self._database).read()
        else:
            with _requests("listing the account's databases"):
                next(iter(self._client.list_databases(max_item_count=1)), None)

    def _require_database(self):
        if not self._database:
            raise PipelineConfigError("Choose a database: the connection leaves it to the pipeline")
        return self._client.get_database_client(self._database)

    def list_namespaces(self) -> list[str]:
        with _requests("listing the account's databases"):
            return sorted(d["id"] for d in self._client.list_databases())

    def list_streams(self) -> list[str]:
        database = self._require_database()
        with _requests(f"listing the containers of {self._database}"):
            return sorted(c["id"] for c in database.list_containers())

    def _container(self, stream: str):
        container = self._require_database().get_container_client(stream)
        if stream not in self._paths:
            # A run asks for the container's usage and its partition key ranges' statistics with
            # this one read, which answers them in a header and the body: no request of their own.
            headers: dict = {}
            asked = (
                {
                    "populate_partition_key_range_statistics": True,
                    "populate_quota_info": True,
                    "response_hook": lambda response, _: headers.update(response),
                }
                if self.discovery_mode == DiscoveryMode.RUN
                else {}
            )
            with _requests(f"the container {self._database}/{stream}"):
                properties = container.read(**asked)
            if asked:
                self._charged(headers)
                self._stats = _container_stats(headers, properties)
            self._paths[stream] = [_segments(p) for p in (properties.get("partitionKey") or {}).get("paths") or []]
            self._rids[stream] = properties.get("_rid")
        return container

    def _payload(self) -> bool:
        return self.read_options.get("json_columns", "fields") == "payload"

    def discover(self, stream: str) -> SourceSchema:
        container = self._container(stream)
        sampled = False
        if self._payload():
            columns = {**_KEYED, PAYLOAD_COLUMN: "jsonb"}
        else:
            types: dict[str, str | None] = {}
            count = 0
            # Typed as each page arrives, never held: a document can be 2 MB.
            with _requests(f"sampling {self._database}/{stream}"):
                for document in container.query_items(
                    query=f"SELECT TOP {_SAMPLE_DOCUMENTS} * FROM c ORDER BY c._ts DESC",
                    enable_cross_partition_query=True,
                    max_item_count=self._page_size(),
                    response_hook=self._charged,
                ):
                    count += 1
                    self._refuse_our_column(stream, document)
                    for name, value in _decimals(document).items():
                        if name in _SYSTEM or name in _KEYED:
                            continue
                        types[name] = _wider(types.get(name), _json_type(value))
            columns = {**_KEYED, **{name: t or "text" for name, t in types.items()}}
            sampled = count >= _SAMPLE_DOCUMENTS
        schema = SourceSchema(
            stream=stream,
            columns=columns,
            not_null=set(_KEYED),
            primary_key=[PARTITION_KEY_COLUMN, ID_COLUMN],
            cursor_columns=[MODIFIED_COLUMN],
            read_options={"json_columns": "payload" if self._payload() else "fields"},
            sampled=sampled,
        )
        self._schemas[stream] = schema
        return schema

    def _refuse_our_column(self, stream: str, document: dict) -> None:
        if PARTITION_KEY_COLUMN in document:
            raise PipelineConfigError(
                f"Document {document.get(ID_COLUMN)} in {self._database}/{stream} has a property named "
                f"{PARTITION_KEY_COLUMN}, which Ferryman adds to every row: read it with Columns set to the whole document"
            )

    def has_unique_key(self, stream: str, columns: list[str]) -> bool | None:
        self._container(stream)
        # The id alone is unique when it is the partition key, as in a container keyed by /id.
        if self._paths[stream] == [[ID_COLUMN]] and ID_COLUMN in columns:
            return True
        return {PARTITION_KEY_COLUMN, ID_COLUMN} <= set(columns)

    def extract(self, stream: str, state: Read | None) -> Iterator[Record]:
        container = self._container(stream)
        schema = self._schemas.get(stream) or self.discover(stream)
        self._resume = None
        if isinstance(state, ChangeRead):
            yield from self._extract_changes(container, stream, schema, state)
            return
        query, parameters = "SELECT * FROM c", None
        if state is not None:
            if state.cursor_column != MODIFIED_COLUMN:
                raise PipelineConfigError(
                    f"A container is read incrementally only by {MODIFIED_COLUMN}, not {state.cursor_column!r}"
                )
            # A query has no snapshot: it reads each page as the container is then, so a document
            # read on an early page and changed before a later one would be stamped below the
            # newest _ts the run reads, and the next run, from that watermark, would miss it. Only
            # documents changed before the read began are taken, less _SETTLE_SECONDS for clocks
            # that disagree; anything changed since is past this run's watermark, for the next.
            conditions = ["c._ts < @until"]
            parameters = [{"name": "@until", "value": self._server_second(container, stream) - _SETTLE_SECONDS}]
            if state.cursor_value is not None:
                # At the watermark again whatever the write mode: _ts counts whole seconds, so a
                # document written later in the second of the newest one read has the same _ts.
                # Writes dedup on the key, so the documents read twice are written once.
                conditions.insert(0, "c._ts >= @since")
                parameters.insert(0, {"name": "@since", "value": _since(state.cursor_value, stream)})
            query += " WHERE " + " AND ".join(conditions)
        row = self._reader(stream, schema)
        with _requests(f"reading {self._database}/{stream}"):
            documents = container.query_items(
                query=query,
                parameters=parameters,
                enable_cross_partition_query=True,
                max_item_count=self._page_size(),
                response_hook=self._charged,
            )
            for document in documents:
                if self._canceled:
                    raise RuntimeError("The read was canceled")
                yield Record(stream=stream, data=row(document), extracted_at=datetime.now(timezone.utc))

    def _reader(self, stream: str, schema: SourceSchema):
        paths = self._paths[stream]
        payload = self._payload()
        data_columns = {c: t for c, t in schema.columns.items() if c not in _KEYED}
        typed = (
            data_columns
            if self.copied_columns is None
            else {c: t for c, t in data_columns.items() if c in set(self.copied_columns)}
        )
        return lambda document: self._row(stream, document, paths, data_columns, typed, payload)

    def _extract_changes(self, container, stream: str, schema: SourceSchema, state: ChangeRead) -> Iterator[Record]:
        # The feed from the places the last run saved, or from the container's beginning: every
        # document it holds, each once, as it now is. A range's place is only ever a whole page's,
        # moved once the page's documents are handed on, so a run that stops between pages has
        # read exactly what its places say. A container made again under the name has another
        # _rid, and is read from its beginning.
        # A capped read (documents_per_run, while the read has parts) stops asking once its
        # readers have been given that many documents: each page asked for is handed on whole, so
        # nothing read is thrown away and the run passes the cap by less than a page a reader.
        # It begins with the range the last part named, so that no range waits behind the same
        # busy ones run after run; a part that stopped early is no snapshot of the container.
        self._place = None
        rid = self._rids[stream]
        prior = state.checkpoint or {}
        saved = _places(prior) if prior.get("container") == rid else None
        self._full_snapshot = fresh = saved is None
        row = self._reader(stream, schema)
        what = f"reading the changes of {self._database}/{stream}"
        if saved is None:
            with _requests(what):
                places = list(container.read_feed_ranges()) or [None]
        else:
            places = saved
        starts = [_start(place) for place in places]
        tokens: list = list(places)
        budget = _Budget((self.read_options.get("documents_per_run") or None) if state.parts else None)
        order = _from(len(starts), None if fresh else prior.get("resume"))
        readers = min(self._feed_readers(), len(starts))
        # The SDK leaves a page's token on its client, where a second thread's request would
        # replace it: readers working at once each get a client of their own.
        clients: list = []
        opened: Callable[[], Any] = (
            (lambda: container)
            if readers == 1
            else functools.partial(self._own_container, stream, clients, threading.local())
        )
        # One page waits here, and each reader holds the one it is handing on.
        pages: queue.Queue = queue.Queue(maxsize=1)
        stop = threading.Event()
        started = _clock()
        ended: dict[int, _End] = {}
        pool = ThreadPoolExecutor(readers, thread_name_prefix="cosmos-feed")
        try:
            for index in order:
                pool.submit(self._read_range, stream, index, starts[index], opened, started, pages, stop, budget)
            while len(ended) < len(starts):
                index, documents, token = pages.get()
                if isinstance(documents, BaseException):
                    raise documents
                if isinstance(documents, _End):
                    ended[index] = documents
                else:
                    for document in documents:
                        if self._canceled:
                            raise RuntimeError("The read was canceled")
                        document.pop(_FEED_ONLY, None)
                        # Tagged INSERT so apply_changes upserts the documents already there.
                        yield Record(
                            stream=stream,
                            data=row(document),
                            extracted_at=datetime.now(timezone.utc),
                            operation=Operation.INSERT,
                        )
                tokens[index] = token or tokens[index]
        finally:
            # A reader stops at its next page, one waiting to hand a page on at once: no thread
            # outlives the read.
            stop.set()
            pool.shutdown(wait=True, cancel_futures=True)
            for client in clients:
                client.close()
        # Every range's place or none: a list short of one would leave its keys unread for good.
        if any(token is None for token in tokens):
            return
        self._place = {"ranges": tokens, "container": rid}
        # The next part begins with the first range this one never got to, else the first it left
        # unfinished.
        left = [i for i in order if not ended[i].begun] or [i for i in order if ended[i].more]
        if left:
            self._place["resume"] = {"range": left[0]}
            # A place this read didn't take (a container made again) begins a new pass.
            self._resume = {"carried_on": not fresh and prior.get("resume") is not None}
            self._full_snapshot = False

    def _own_container(self, stream: str, clients: list, mine):
        # The calling thread's own client, made for its first range and kept for its later ones.
        if not hasattr(mine, "container"):
            client = _client(self._url, self._credential)
            clients.append(client)
            mine.container = client.get_database_client(self._database).get_container_client(stream)
        return mine.container

    def _read_range(self, stream: str, index: int, start: dict, opened, started: int, pages, stop, budget) -> None:
        # One of the feed's ranges, on a thread of its own: each page whole, with the token the
        # SDK left at its end, then how it ended with the range's last token.
        try:
            token = start.get("continuation")
            if not budget.left():
                # Nothing asked for: the range keeps the place it was given.
                _hand(pages, stop, (index, _End(begun=False, more=True), None))
                return
            requested = more = False
            with _requests(f"reading the changes of {self._database}/{stream}"):
                container = opened()
                asked = {"max_item_count": self._page_size(), "response_hook": self._charged}
                feed = container.query_items_change_feed(**start, **asked).by_page()
                seen = False
                caught_up = 0
                while not stop.is_set():
                    if not budget.left():
                        more = True
                        break
                    try:
                        page = next(feed, None)
                    except ValueError:
                        # The SDK reads the token as it asks for the first page.
                        raise PipelineConfigError(
                            f"The saved place in the changes of {self._database}/{stream} can't be read: "
                            f"restart the pipeline from the beginning"
                        ) from None
                    requested = True
                    if page is None:
                        break
                    seen = True
                    documents = list(page)
                    token = container.client_connection.last_response_headers.get("etag") or token
                    budget.take(len(documents))
                    stamps = [d.get(MODIFIED_COLUMN) for d in documents]
                    newest = max((s for s in stamps if isinstance(s, int)), default=None)
                    if not _hand(pages, stop, (index, documents, token)):
                        return
                    # A range written faster than it is read never runs out of changes. The SDK
                    # takes a page from each of a token's ranges in turn (one, until a split), so
                    # once as many pages in a row as it has held only documents changed since
                    # this run began, each is past that moment, and the rest is the next run's.
                    # Only when to stop is judged by this clock and that count, never what was read.
                    caught_up = caught_up + 1 if newest is not None and newest > started else 0
                    if caught_up and caught_up >= _spans(token):
                        break
                if requested and not seen:
                    token = container.client_connection.last_response_headers.get("etag") or token
            # A reader the cap ended before its first request has no token of this range's: the
            # client's last headers are another range's.
            _hand(pages, stop, (index, _End(begun=requested, more=more), token if requested else None))
        except BaseException as exc:  # noqa: BLE001
            _hand(pages, stop, (index, exc, None))

    def checkpoint(self) -> dict | None:
        return self._place

    def resume_position(self) -> dict | None:
        return self._resume

    @classmethod
    def part_problem(cls, read_strategy, read_options: dict) -> str | None:
        if not read_options.get("documents_per_run"):
            return None
        if read_strategy != ReadStrategy.CDC:
            return (
                f"Documents per run caps a CDC read; a {read_strategy.value} pipeline reads every document it "
                f"needs in one run: set Documents per run to 0"
            )
        return None

    def _page_size(self) -> int:
        return self.read_options.get("page_size", _DEFAULT_PAGE_SIZE)

    def _feed_readers(self) -> int:
        return self.read_options.get("feed_readers", _DEFAULT_FEED_READERS)

    def _charged(self, headers, _result=None) -> None:
        # Each request's charge, as the service states it in the response: read, never asked for.
        # A CDC read's requests answer on its readers' threads.
        try:
            charge = float(headers.get(_CHARGE_HEADER) or 0)
        except (TypeError, ValueError):
            return
        with self._charge_lock:
            self._charge += charge

    def source_stats(self) -> dict | None:
        # With the request units the run's requests were charged, from the container's read and
        # the sample that types the columns on: what the page size is tuned against.
        stats = dict(self._stats or {})
        if self._charge > 0:
            stats["request_units"] = round(self._charge, 2)
        return stats or None

    def extracted_full_snapshot(self) -> bool:
        return self._full_snapshot

    def _server_second(self, container, stream: str) -> int:
        # The service's own clock, in whole seconds: the earliest any partition answering gives.
        with _requests(f"reading the time of {self._database}/{stream}"):
            times = [
                t
                for t in container.query_items(
                    query="SELECT VALUE GetCurrentTimestamp()",
                    enable_cross_partition_query=True,
                    response_hook=self._charged,
                )
                if isinstance(t, (int, float)) and not isinstance(t, bool)
            ]
        if not times:
            raise ConnectionError(f"Azure Cosmos DB didn't give its time for {self._database}/{stream}")
        return int(min(times)) // 1000

    def _row(self, stream, raw: dict, paths, data_columns: dict, typed: dict, payload: bool) -> dict:
        document = _decimals(raw)
        row = {
            PARTITION_KEY_COLUMN: _partition_key(raw, paths),
            ID_COLUMN: document.get(ID_COLUMN),
            MODIFIED_COLUMN: document.get(MODIFIED_COLUMN),
        }
        body = {k: v for k, v in document.items() if k not in _SYSTEM}
        if payload:
            try:
                row[PAYLOAD_COLUMN] = JsonText(_json_text(body))
            except ValueError:
                raise PipelineConfigError(f"A document in {self._database}/{stream} holds {HALF_CHARACTER}") from None
            return row
        self._refuse_our_column(stream, body)
        # A column list never copies a property the newest documents don't have (#210).
        unknown = [k for k in body if k not in _KEYED and k not in data_columns] if self.copied_columns is None else []
        if unknown:
            raise PipelineConfigError(
                f"Document {row[ID_COLUMN]} in {self._database}/{stream} has a property the container's newest "
                f"documents don't ({unknown[0]}): columns come from the newest {_SAMPLE_DOCUMENTS}. Read it with "
                f"Columns set to the whole document"
            )
        for column, pg_type in typed.items():
            try:
                row[column] = _fit(body.get(column), pg_type)
            except ValueError:
                raise PipelineConfigError(
                    f"Document {row[ID_COLUMN]} in {self._database}/{stream}: {column} holds "
                    f"{_kind(body[column])}, which doesn't fit its type {pg_type}, worked out from the "
                    f"container's newest documents"
                ) from None
        return row

    def cancel(self) -> None:
        # Stops the read at its next document; a page already requested finishes first.
        self._canceled = True

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None


def _count(value) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _container_stats(headers: dict, properties: dict) -> dict | None:
    # The container as Cosmos DB counted it when the run read its properties: the usage header
    # (documentsCount, and documentsSize and collectionSize in kilobytes), and each partition
    # key range's own statistics where the service gives them. Its figures are estimates. A
    # range's largest logical partitions are named there by their key's values, which are a
    # row's: only the largest one's size is kept.
    usage = {}
    for part in str(headers.get(_USAGE_HEADER) or "").split(";"):
        name, _, value = part.partition("=")
        usage[name.strip()] = value.strip()
    stats: dict = {}
    for key, name in (
        ("documents", "documentsCount"),
        ("documents_kb", "documentsSize"),
        ("size_kb", "collectionSize"),
    ):
        number = _count(usage.get(name))
        if number is not None:
            stats[key] = number
    partitions = []
    ranges = properties.get("statistics")
    for item in ranges if isinstance(ranges, list) else []:
        if not isinstance(item, dict):
            continue
        partition: dict = {"id": str(item.get("id"))}
        for key, name in (("documents", "documentCount"), ("size_kb", "sizeInKB")):
            number = _count(item.get(name))
            if number is not None:
                partition[key] = number
        keys = item.get("partitionKeys")
        sizes = [_count(k.get("sizeInKB")) for k in keys if isinstance(k, dict)] if isinstance(keys, list) else []
        largest = max((size for size in sizes if size is not None), default=None)
        if largest is not None:
            partition["largest_key_kb"] = largest
        partitions.append(partition)
    if partitions:
        stats["partitions"] = partitions
    return stats or None


@dataclass(frozen=True)
class _End:
    # How a range's reader ended: whether it asked for anything, and whether the cap ended it
    # before the feed did.
    begun: bool
    more: bool


class _Budget:
    # The documents a capped read's readers may still ask for, between them; None, any number.
    def __init__(self, limit: int | None) -> None:
        self._left = limit
        self._lock = threading.Lock()

    def left(self) -> bool:
        with self._lock:
            return self._left is None or self._left > 0

    def take(self, documents: int) -> None:
        with self._lock:
            if self._left is not None:
                self._left -= documents


def _start(place) -> dict:
    # What the feed is asked for at a place: the SDK's token, a feed range not read yet, or
    # (None) a container that gave no ranges.
    if isinstance(place, str):
        return {"continuation": place}
    if place is None:
        return {"start_time": _FEED_START}
    return {"feed_range": place, "start_time": _FEED_START}


def _from(count: int, resume) -> list[int]:
    # The ranges in the order a read takes them up: from the one the last part named, round
    # again to the one before it. A place that names none, or one that isn't there, is the first.
    first = resume.get("range") if isinstance(resume, dict) else 0
    if isinstance(first, bool) or not isinstance(first, int) or not 0 <= first < count:
        first = 0
    return [(first + n) % count for n in range(count)]


def _places(checkpoint: dict) -> list | None:
    # A checkpoint's places. One saved before ranges were read at once holds a single token for
    # the whole container, which stays one reader's.
    ranges = checkpoint.get("ranges")
    if isinstance(ranges, list) and ranges:
        return ranges
    token = checkpoint.get("continuation")
    return [token] if token is not None else None


def _spans(token: str | None) -> int:
    # How many ranges the SDK is following inside a token (base64 JSON, a continuation per
    # range): more than one after a split, or in a token for the whole container. Read only to
    # judge when a reader has caught up; one that can't be read counts as one, which stops
    # sooner and leaves the rest to the next run.
    try:
        return max(1, len(json.loads(base64.b64decode(token or ""))["continuation"]["continuation"]))
    except (ValueError, KeyError, TypeError):
        return 1


def _hand(pages, stop, item) -> bool:
    # Onto the queue, unless the read has ended and nobody is taking from it.
    while not stop.is_set():
        try:
            pages.put(item, timeout=0.1)
            return True
        except queue.Full:
            continue
    return False


def _clock() -> int:
    return int(time.time())


def _since(value, stream: str) -> int:
    # The watermark as the executor stored a _ts. One that isn't one is the user's to fix, never
    # retried, and the message goes out in alerts: the value's kind, never the value.
    try:
        return int(value)
    except (TypeError, ValueError):
        raise PipelineConfigError(
            f"The watermark, {_kind(value)}, isn't a value of {stream}'s {MODIFIED_COLUMN}"
        ) from None
