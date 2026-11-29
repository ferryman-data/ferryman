import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from ferryman import cloud
from ferryman.connectors.base import BaseSource, JsonText, SourceSchema
from ferryman.connectors.endpoints import CONNECT_TIMEOUT_SECONDS, check_endpoint
from ferryman.connectors.json_values import _fit, _json_text, _json_type, _kind, _wider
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
# A partition key path a document doesn't have, in _partition_key: a key's value is never an object.
_ABSENT: dict = {}
# An INCREMENTAL run reads only documents changed this long before the server's time when it starts
# (see extract): a guess at how far apart the clocks stamping _ts may be, never measured. A larger
# one only leaves the newest changes to the next run.
_SETTLE_SECONDS = 60
# A CDC run reads the container's change feed in latest version mode: each document as it now is,
# in the order it last changed within its partition, and never a delete. Its place is the SDK's
# continuation token, taken at the end of a page.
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


@contextmanager
def _requests(what: str):
    from azure.cosmos.exceptions import CosmosHttpResponseError

    try:
        yield
    except CosmosHttpResponseError as exc:
        lines = str(exc.http_error_message or "").strip().splitlines()
        reason = lines[0][:200] if lines else ""
        if exc.status_code == 404:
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
        },
        "additionalProperties": False,
    }

    def __init__(self) -> None:
        self._client: Any = None
        self._database: str | None = None
        self._paths: dict[str, list[list[str]]] = {}
        self._rids: dict[str, str | None] = {}
        self._stats: dict | None = None
        self._charge = 0.0
        self._place: dict | None = None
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
        check_endpoint(host, 443)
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

    def extract(self, stream: str, state: dict | None) -> Iterator[Record]:
        container = self._container(stream)
        schema = self._schemas.get(stream) or self.discover(stream)
        if state is not None and "slot" in state:
            yield from self._extract_changes(container, stream, schema, state)
            return
        query, parameters = "SELECT * FROM c", None
        if state is not None:
            if state.get("cursor_column") != MODIFIED_COLUMN:
                raise PipelineConfigError(
                    f"A container is read incrementally only by {MODIFIED_COLUMN}, not {state.get('cursor_column')!r}"
                )
            # A query has no snapshot: it reads each page as the container is then, so a document
            # read on an early page and changed before a later one would be stamped below the
            # newest _ts the run reads, and the next run, from that watermark, would miss it. Only
            # documents changed before the read began are taken, less _SETTLE_SECONDS for clocks
            # that disagree; anything changed since is past this run's watermark, for the next.
            conditions = ["c._ts < @until"]
            parameters = [{"name": "@until", "value": self._server_second(container, stream) - _SETTLE_SECONDS}]
            if state.get("cursor_value") is not None:
                # At the watermark again whatever the write mode: _ts counts whole seconds, so a
                # document written later in the second of the newest one read has the same _ts.
                # Writes dedup on the key, so the documents read twice are written once.
                conditions.insert(0, "c._ts >= @since")
                parameters.insert(0, {"name": "@since", "value": _since(state["cursor_value"], stream)})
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

    def _extract_changes(self, container, stream: str, schema: SourceSchema, state: dict) -> Iterator[Record]:
        # The feed from the place the last run saved, or from the container's beginning: every
        # document it holds, each once, as it now is. A place is only ever a whole page's, so a
        # run that stops between pages has read exactly what its place says. A container made
        # again under the name has another _rid, and is read from its beginning.
        self._place = None
        rid = self._rids[stream]
        prior = state.get("checkpoint") or {}
        token = prior.get("continuation") if prior.get("container") == rid else None
        self._full_snapshot = token is None
        row = self._reader(stream, schema)
        started = _clock()
        ranges = None
        caught_up = 0
        with _requests(f"reading the changes of {self._database}/{stream}"):
            asked = {"max_item_count": self._page_size(), "response_hook": self._charged}
            if token is None:
                pages = container.query_items_change_feed(start_time=_FEED_START, **asked).by_page()
            else:
                pages = container.query_items_change_feed(continuation=token, **asked).by_page()
            seen = False
            while True:
                try:
                    page = next(pages, None)
                except ValueError:
                    # The SDK reads the token as it asks for the first page.
                    raise PipelineConfigError(
                        f"The saved place in the changes of {self._database}/{stream} can't be read: "
                        f"restart the pipeline from the beginning"
                    ) from None
                if page is None:
                    break
                seen = True
                newest = None
                for document in page:
                    if self._canceled:
                        raise RuntimeError("The read was canceled")
                    stamp = document.get(MODIFIED_COLUMN)
                    if isinstance(stamp, int) and (newest is None or stamp > newest):
                        newest = stamp
                    document.pop(_FEED_ONLY, None)
                    # Tagged INSERT so apply_changes upserts the documents already there.
                    yield Record(
                        stream=stream,
                        data=row(document),
                        extracted_at=datetime.now(timezone.utc),
                        operation=Operation.INSERT,
                    )
                token = container.client_connection.last_response_headers.get("etag") or token
                # A container written faster than it is read never runs out of changes. The SDK
                # takes a page from each of the container's ranges in turn, so once as many pages
                # in a row as it has ranges held only documents changed since this run began,
                # every range is past that moment, and the rest is the next run's. Only when to
                # stop is judged by this clock, never what was read.
                caught_up = caught_up + 1 if newest is not None and newest > started else 0
                if caught_up:
                    if ranges is None:
                        ranges = max(1, len(list(container.read_feed_ranges())))
                    if caught_up >= ranges:
                        break
            if not seen:
                token = container.client_connection.last_response_headers.get("etag") or token
        if token is not None:
            self._place = {"continuation": token, "container": rid}

    def checkpoint(self) -> dict | None:
        return self._place

    def _page_size(self) -> int:
        return self.read_options.get("page_size", _DEFAULT_PAGE_SIZE)

    def _charged(self, headers, _result=None) -> None:
        # Each request's charge, as the service states it in the response: read, never asked for.
        try:
            self._charge += float(headers.get(_CHARGE_HEADER) or 0)
        except (TypeError, ValueError):
            pass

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
            row[PAYLOAD_COLUMN] = JsonText(_json_text(body))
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
