import base64
import copy
import json
import threading
import zlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from azure.core.credentials import TokenCredential
from azure.cosmos.exceptions import CosmosHttpResponseError, CosmosResourceNotFoundError

from ferryman.connectors.base import JsonText
from ferryman.connectors.endpoints import Endpoint
from ferryman.connectors.sources import azure_cosmos
from ferryman.connectors.sources.azure_cosmos import AzureCosmosSource
from ferryman.connectors.validation import checked_read_options, validate_row_cap, validate_source_stream
from ferryman.enums import DiscoveryMode, Operation, ReadStrategy, WriteMode
from ferryman.errors import PipelineConfigError
from tests.reads import read_of

KEY = base64.b64encode(b"account key").decode()
HOST = "contoso-orders.documents.azure.com"


def _document(id, ts, pk="eu", **properties):
    # As the service returns one: its own properties beside the document's.
    return {
        "id": id,
        "region": pk,
        **properties,
        "_rid": "rid",
        "_self": "dbs/x/colls/y/docs/z",
        "_etag": '"0000"',
        "_attachments": "attachments/",
        "_ts": ts,
    }


class FakeContainer:
    def __init__(self, name, paths=("/region",)):
        self.name = name
        self.paths = list(paths)
        self.documents: list[dict] = []
        self.queries: list[dict] = []
        self.refuse: CosmosHttpResponseError | None = None
        # The service's clock, in milliseconds, as GetCurrentTimestamp() answers per partition.
        self.now_ms = [4_000_000_000_000]
        # Called after each document a read yields, as a later page is fetched: writes between pages.
        self.between_pages = None
        # The change feed: how many partition key ranges the container has, the order its
        # documents last changed in (their place in `documents`: a changed one is appended anew),
        # and where the SDK leaves the continuation token after each page.
        self.rid = f"rid-{name}"
        # What the container's read answers of its size: the usage header, and each partition
        # key range's statistics (None: none given, as the emulator).
        self.reads: list[dict] = []
        self.usage = "documentsCount=0;documentsSize=0;collectionSize=0"
        # What the container's read and the clock query say they were charged (None: nothing).
        self.read_charge: str | None = None
        self.clock_charge: str | None = None
        self.statistics: list | None = None
        self.ranges = 1
        self.feed_calls: list[dict] = []
        # The max_item_count each read asked for, and how many feed requests were charged.
        self.page_sizes: list = []
        self.feed_requests = 0
        self.between_feed_pages = None
        self._lsns: dict[int, int] = {}
        self._lsn = 0
        # Readers ask from threads of their own.
        self._lock = threading.RLock()

    def read(self, populate_partition_key_range_statistics=None, populate_quota_info=None, response_hook=None):
        self.reads.append({"statistics": populate_partition_key_range_statistics, "quota": populate_quota_info})
        if self.refuse is not None:
            raise self.refuse
        properties = {"id": self.name, "_rid": self.rid, "partitionKey": {"paths": self.paths, "kind": "Hash"}}
        # As the service: the usage header only when asked for, and the ranges' statistics too.
        if populate_quota_info and response_hook is not None:
            charge = {"x-ms-request-charge": self.read_charge} if self.read_charge is not None else {}
            response_hook({"x-ms-resource-usage": self.usage, **charge}, properties)
        if populate_partition_key_range_statistics and self.statistics is not None:
            properties["statistics"] = copy.deepcopy(self.statistics)
        return properties

    def read_feed_ranges(self):
        return iter([{"Range": {"min": str(n), "max": str(n + 1)}} for n in range(self.ranges)])

    def _feed(self):
        # Each document with the sequence number of its last change, in its range.
        held = {id(d) for d in self.documents}
        self._lsns = {key: lsn for key, lsn in self._lsns.items() if key in held}
        for document in self.documents:
            if id(document) not in self._lsns:
                self._lsn += 1
                self._lsns[id(document)] = self._lsn
        return sorted(
            (self._lsns[id(d)], zlib.crc32(str(d.get("region")).encode()) % self.ranges, d) for d in self.documents
        )

    def query_items_change_feed(
        self, connection, start_time=None, continuation=None, feed_range=None, max_item_count=None, response_hook=None
    ):
        self.feed_calls.append({"start_time": start_time, "continuation": continuation, "feed_range": feed_range})
        self.page_sizes.append(max_item_count)
        size = max_item_count or 100
        pages = lambda: self._feed_pages(connection, start_time, continuation, feed_range, size, response_hook)  # noqa: E731
        return SimpleNamespace(by_page=pages)

    def _token(self, held):
        # In the SDK's shape: the ranges it follows, each with its own place, in the order it
        # will ask them.
        ranges = [{"token": str(at), "range": {"min": str(n), "max": str(n + 1)}} for n, at in held]
        state = {"v": "v2", "rid": self.rid, "continuation": {"v": "v2", "rid": self.rid, "continuation": ranges}}
        return base64.b64encode(json.dumps(state).encode()).decode()

    def _feed_pages(self, connection, start_time, continuation, feed_range, size, charged=None):
        # As the SDK's: the token is read when the first page is asked for, a page comes from each
        # of its ranges in turn (one feed range's alone, or the whole container's), the token is
        # left on the client that asked, and the feed ends once every range in a row had nothing.
        if continuation is None:
            assert start_time == "Beginning", start_time
            numbers = range(self.ranges) if feed_range is None else [int(feed_range["Range"]["min"])]
            held = [[n, 0] for n in numbers]
        else:
            assert feed_range is None and start_time is None
            state = json.loads(base64.b64decode(continuation, validate=True))
            held = [[int(r["range"]["min"]), int(r["token"])] for r in state["continuation"]["continuation"]]
        quiet = 0
        while quiet < len(held):
            with self._lock:
                current = held[0]
                page = [(lsn, d) for lsn, r, d in self._feed() if r == current[0] and lsn > current[1]][:size]
                if page:
                    current[1] = page[-1][0]
                held.append(held.pop(0))
                connection.last_response_headers = {"etag": self._token(held)}
                if charged is not None:
                    # A request is charged whether or not it held a document.
                    self.feed_requests += 1
                    charged({"x-ms-request-charge": "1.5"}, None)
                documents = [{**copy.deepcopy(d), "_lsn": lsn} for lsn, d in page]
            if not page:
                quiet += 1
                continue
            quiet = 0
            yield iter(documents)
            if self.between_feed_pages is not None:
                with self._lock:
                    self.between_feed_pages()

    def query_items(
        self, query, parameters=None, enable_cross_partition_query=None, max_item_count=None, response_hook=None
    ):
        if query == "SELECT VALUE GetCurrentTimestamp()":
            if response_hook is not None and self.clock_charge is not None:
                response_hook({"x-ms-request-charge": self.clock_charge}, None)
            return iter(list(self.now_ms))
        self.queries.append({"query": query, "parameters": parameters, "cross": enable_cross_partition_query})
        self.page_sizes.append(max_item_count)
        if query.startswith("SELECT TOP "):
            documents = sorted(copy.deepcopy(self.documents), key=lambda d: d["_ts"], reverse=True)
            return iter(documents[: int(query.split()[2])])
        values = {p["name"]: p["value"] for p in parameters or []}
        return self._pages(values)

    def _pages(self, values):
        # Each document as the container holds it when its page is read, as a query without a
        # snapshot reads it, documents written during the read included.
        index = 0
        while index < len(self.documents):
            document = self.documents[index]
            index += 1
            if "@since" in values and document["_ts"] < values["@since"]:
                continue
            if "@until" in values and document["_ts"] >= values["@until"]:
                continue
            yield copy.deepcopy(document)
            if self.between_pages is not None:
                self.between_pages()


class FakeContainerClient:
    # A client's own handle on a container: the SDK leaves each page's token on the client that
    # asked for it, so two clients never see each other's.
    def __init__(self, container):
        self._container = container
        self.client_connection = SimpleNamespace(last_response_headers={})

    def __getattr__(self, name):
        return getattr(self._container, name)

    def query_items_change_feed(self, **asked):
        return self._container.query_items_change_feed(self.client_connection, **asked)


class FakeDatabase:
    def __init__(self, name, containers):
        self.name = name
        self.containers = containers

    def read(self):
        return {"id": self.name}

    def list_containers(self):
        return iter([{"id": name} for name in self.containers])

    def get_container_client(self, name):
        if name not in self.containers:
            missing = FakeContainer(name)
            missing.refuse = CosmosResourceNotFoundError(status_code=404, message="Resource Not Found")
            return missing
        return FakeContainerClient(self.containers[name])


class FakeClient:
    def __init__(self, account=None):
        # Another client of the same account reaches the same containers.
        self.containers = (
            account.containers
            if account
            else {"orders": FakeContainer("orders"), "customers": FakeContainer("customers")}
        )
        self.databases = {"sales": FakeDatabase("sales", self.containers), "archive": FakeDatabase("archive", {})}
        self.made: list[tuple] = []
        self.others: list[FakeClient] = []
        self.closed = False

    def list_databases(self, max_item_count=None):
        return iter([{"id": name} for name in self.databases])

    def get_database_client(self, name):
        if name not in self.databases:
            database = FakeDatabase(name, {})
            database.read = lambda: (_ for _ in ()).throw(
                CosmosResourceNotFoundError(status_code=404, message="NotFound")
            )
            return database
        return self.databases[name]

    def close(self):
        self.closed = True


@pytest.fixture
def cosmos(mocker):
    fake = FakeClient()

    def make(url, credential):
        fake.made.append((url, credential))
        if len(fake.made) == 1:
            return fake
        fake.others.append(FakeClient(fake))
        return fake.others[-1]

    mocker.patch.object(azure_cosmos, "check_endpoint", return_value=Endpoint("192.0.2.20", False))
    mocker.patch.object(azure_cosmos, "_client", side_effect=make)
    return fake


def _source(config=None, token=None, renew=None, options=None) -> AzureCosmosSource:
    source = AzureCosmosSource(
        read_options=checked_read_options(AzureCosmosSource, {"options": options} if options is not None else None)
    )
    source.cloud_token = token
    source.renew_cloud_token = renew
    source.connect({"account": "contoso-orders", "database": "sales", "key": KEY, **(config or {})})
    return source


def _rows(source, stream="orders", state=None):
    return [r.data for r in source.extract(stream, read_of(state))]


def _jwt(expires: datetime) -> str:
    def part(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'RS256'})}.{part({'exp': int(expires.timestamp())})}.sig"


# --- connecting -------------------------------------------------------------------------------


def test_connect_checks_the_account_host_and_signs_in_with_the_key(cosmos):
    _source()
    azure_cosmos.check_endpoint.assert_called_once_with(HOST, 443, https=True)
    assert cosmos.made == [(f"https://{HOST}:443/", KEY)]


def test_connect_refuses_an_account_that_isnt_a_name_before_any_request(cosmos):
    with pytest.raises(PipelineConfigError, match="Cosmos DB account's name"):
        _source({"account": "evil.example.com#"})
    azure_cosmos.check_endpoint.assert_not_called()
    assert cosmos.made == []


def test_connect_needs_a_key_or_a_cloud_credential(cosmos):
    with pytest.raises(PipelineConfigError, match="account key, or sign in with a cloud credential"):
        _source({"key": None})


def test_a_key_that_isnt_one_is_a_configuration_error(mocker):
    mocker.patch.object(azure_cosmos, "check_endpoint", return_value=Endpoint("192.0.2.20", False))
    mocker.patch.object(azure_cosmos, "_client", side_effect=ValueError("Incorrect padding"))
    with pytest.raises(PipelineConfigError, match="isn't a Cosmos DB key"):
        _source()


def test_a_refused_sign_in_is_retried_and_names_no_key(mocker):
    mocker.patch.object(azure_cosmos, "check_endpoint", return_value=Endpoint("192.0.2.20", False))
    refusal = CosmosHttpResponseError(status_code=401, message="The input authorization token can't serve the request.")
    mocker.patch.object(azure_cosmos, "_client", side_effect=refusal)
    with pytest.raises(ConnectionError) as exc:
        _source()
    assert not isinstance(exc.value, PipelineConfigError)
    assert "HTTP 401" in str(exc.value) and KEY not in str(exc.value)


def test_a_database_that_isnt_there_fails_the_connection(cosmos):
    with pytest.raises(PipelineConfigError, match="the database nowhere wasn't found"):
        _source({"database": "nowhere"})


def test_a_cloud_credential_signs_in_with_its_token_and_renews_it_before_it_expires(cosmos):
    now = datetime.now(timezone.utc)
    near, fresh = _jwt(now + timedelta(minutes=2)), _jwt(now + timedelta(hours=1))
    made = []

    def renew():
        made.append(fresh)
        return fresh

    _source({"key": None}, token=near, renew=renew)
    ((_, credential),) = cosmos.made
    assert isinstance(credential, TokenCredential)
    first = credential.get_token(f"https://{HOST}/.default")
    assert first.token == fresh and made == [fresh]
    assert first.expires_on == int((now + timedelta(hours=1)).timestamp())
    assert credential.get_token(f"https://{HOST}/.default").token == fresh and made == [fresh]


def test_a_token_whose_expiry_cant_be_read_is_kept_for_45_minutes(cosmos):
    _source({"key": None}, token="opaque", renew=lambda: "renewed")
    ((_, credential),) = cosmos.made
    token = credential.get_token("scope")
    assert token.token == "opaque"
    left = token.expires_on - datetime.now(timezone.utc).timestamp()
    assert 44 * 60 < left <= 45 * 60


def test_close_closes_the_client(cosmos):
    _source().close()
    assert cosmos.closed


# --- listing ----------------------------------------------------------------------------------


def test_lists_the_accounts_databases_and_the_databases_containers(cosmos):
    source = _source()
    assert source.list_namespaces() == ["archive", "sales"]
    assert source.list_streams() == ["customers", "orders"]


def test_listing_containers_needs_a_database(cosmos):
    source = _source({"database": None})
    with pytest.raises(PipelineConfigError, match="Choose a database"):
        source.list_streams()


def test_a_container_that_isnt_there_is_a_configuration_error(cosmos):
    with pytest.raises(PipelineConfigError, match="sales/gone wasn't found"):
        _source().discover("gone")


# --- discovering columns ----------------------------------------------------------------------


def test_columns_come_from_the_newest_documents_typed_from_their_values(cosmos):
    cosmos.containers["orders"].documents = [
        _document("1", 100, qty=2, price=1.5, note="a", tags=["x"], address={"city": "Oslo"}, gone=None),
        _document("2", 200, qty=3, price=2, note="b"),
    ]
    schema = _source().discover("orders")
    assert schema.columns == {
        "_partition_key": "text",
        "id": "text",
        "_ts": "bigint",
        "region": "text",
        "qty": "bigint",
        "price": "numeric",
        "note": "text",
        "tags": "jsonb",
        "address": "jsonb",
        "gone": "text",
    }
    assert schema.primary_key == ["_partition_key", "id"]
    assert schema.not_null == {"_partition_key", "id", "_ts"}
    assert schema.cursor_columns == ["_ts"]
    assert schema.read_options == {"json_columns": "fields"}
    assert schema.sampled is False
    (query,) = cosmos.containers["orders"].queries
    assert query == {"query": "SELECT TOP 1000 * FROM c ORDER BY c._ts DESC", "parameters": None, "cross": True}


def test_a_sample_that_fills_its_limit_says_a_run_may_find_more(cosmos, monkeypatch):
    monkeypatch.setattr(azure_cosmos, "_SAMPLE_DOCUMENTS", 2)
    cosmos.containers["orders"].documents = [_document(str(i), i, old=1) for i in range(3)]
    cosmos.containers["orders"].documents[-1]["new"] = "x"
    schema = _source().discover("orders")
    assert schema.sampled is True
    assert "new" in schema.columns


def test_the_whole_document_mode_has_one_payload_column_and_samples_nothing(cosmos):
    schema = _source(options={"json_columns": "payload"}).discover("orders")
    assert schema.columns == {"_partition_key": "text", "id": "text", "_ts": "bigint", "payload": "jsonb"}
    assert schema.read_options == {"json_columns": "payload"}
    assert cosmos.containers["orders"].queries == []


def test_a_property_named_like_the_partition_key_column_is_refused(cosmos):
    cosmos.containers["orders"].documents = [_document("1", 1, _partition_key="mine")]
    with pytest.raises(PipelineConfigError, match="Document 1 .* property named _partition_key"):
        _source().discover("orders")


def test_a_property_named_like_the_partition_key_column_outside_the_sample_is_refused(cosmos, monkeypatch):
    monkeypatch.setattr(azure_cosmos, "_SAMPLE_DOCUMENTS", 1)
    cosmos.containers["orders"].documents = [_document("old", 1, _partition_key="mine"), _document("new", 2)]
    with pytest.raises(PipelineConfigError, match="Document old .* property named _partition_key"):
        _rows(_source())


def test_the_whole_document_keeps_a_property_named_like_the_partition_key_column(cosmos):
    cosmos.containers["orders"].documents = [_document("1", 1, _partition_key="mine")]
    (row,) = _rows(_source(options={"json_columns": "payload"}))
    assert row["_partition_key"] == '["eu"]' and json.loads(row["payload"])["_partition_key"] == "mine"


# --- reading ----------------------------------------------------------------------------------


def test_a_full_read_copies_each_document_keyed_by_its_partition_key_and_id(cosmos):
    cosmos.containers["orders"].documents = [_document("1", 100, qty=2, price=0.1), _document("1", 101, pk="us", qty=5)]
    source = _source()
    rows = _rows(source)
    assert rows == [
        {"_partition_key": '["eu"]', "id": "1", "_ts": 100, "region": "eu", "qty": 2, "price": Decimal("0.1")},
        {"_partition_key": '["us"]', "id": "1", "_ts": 101, "region": "us", "qty": 5, "price": None},
    ]
    assert cosmos.containers["orders"].queries[-1] == {"query": "SELECT * FROM c", "parameters": None, "cross": True}


def test_the_whole_document_is_its_properties_without_cosmos_dbs_own(cosmos):
    cosmos.containers["orders"].documents = [_document("1", 100, total=12.25, lines=[{"sku": "a"}])]
    (row,) = _rows(_source(options={"json_columns": "payload"}))
    assert isinstance(row["payload"], JsonText)
    assert json.loads(row["payload"]) == {
        "id": "1",
        "region": "eu",
        "total": 12.25,
        "lines": [{"sku": "a"}],
        "_ts": 100,
    }
    assert row["_partition_key"] == '["eu"]' and row["_ts"] == 100


@pytest.mark.parametrize(
    "paths, document, key",
    [
        (["/address/country"], {"address": {"country": "NO"}}, '["NO"]'),
        (["/tenant", "/user"], {"tenant": "t1", "user": 7}, '["t1",7]'),
        (["/region"], {}, "[{}]"),
        (["/region"], {"region": None}, "[null]"),
        (["/region"], {"region": "Zürich"}, '["Zürich"]'),
        (["/region"], {"region": 1.5}, "[1.5]"),
        (['/"order region"'], {"order region": "eu"}, '["eu"]'),
        (['/"region/name"'], {"region/name": "eu"}, '["eu"]'),
        (["/'region/name'"], {"region/name": "eu"}, '["eu"]'),
        (['/"address"/zip'], {"address": {"zip": "0150"}}, '["0150"]'),
        ([], {}, "[]"),
    ],
)
def test_the_partition_key_column_holds_each_paths_value_as_json(cosmos, paths, document, key):
    cosmos.containers["orders"] = FakeContainer("orders", paths)
    cosmos.containers["orders"].documents = [{"id": "1", "_ts": 1, **document}]
    (row,) = _rows(_source(options={"json_columns": "payload"}))
    assert row["_partition_key"] == key


def test_documents_differing_in_a_quoted_partition_key_segment_stay_two_rows(cosmos):
    cosmos.containers["orders"] = FakeContainer("orders", ['/"region/name"'])
    cosmos.containers["orders"].documents = [
        {"id": "1", "_ts": 1, "region/name": "eu"},
        {"id": "1", "_ts": 2, "region/name": "us"},
    ]
    keys = [r["_partition_key"] for r in _rows(_source(options={"json_columns": "payload"}))]
    assert keys == ['["eu"]', '["us"]']


def test_partition_keys_differing_only_in_a_nul_stay_two_keys(cosmos):
    cosmos.containers["orders"].documents = [_document("1", 1, pk="a\x00b"), _document("1", 2, pk="ab")]
    keys = [r["_partition_key"] for r in _rows(_source(options={"json_columns": "payload"}))]
    assert keys == ['["a\\u0000b"]', '["ab"]']
    assert all("\x00" not in key for key in keys)


def test_an_incremental_read_reads_at_its_watermark_whatever_the_write_mode(cosmos):
    container = cosmos.containers["orders"]
    container.documents = [_document("1", 99), _document("2", 100), _document("3", 101)]
    state = {"cursor_column": "_ts", "cursor_value": 100, "inclusive": False}
    assert [r["id"] for r in _rows(_source(), state=state)] == ["2", "3"]
    assert container.queries[-1]["query"] == "SELECT * FROM c WHERE c._ts >= @since AND c._ts < @until"
    assert container.queries[-1]["parameters"] == [
        {"name": "@since", "value": 100},
        {"name": "@until", "value": 4_000_000_000 - 60},
    ]


def test_an_incremental_read_takes_only_what_changed_a_minute_before_the_services_clock(cosmos):
    container = cosmos.containers["orders"]
    container.now_ms = [1_000_000, 999_500]  # two partitions' clocks: the earlier counts
    container.documents = [_document("old", 938), _document("settling", 939), _document("new", 999)]
    rows = _rows(_source(), state={"cursor_column": "_ts", "cursor_value": None, "inclusive": True})
    assert [r["id"] for r in rows] == ["old"]
    assert container.queries[-1]["parameters"] == [{"name": "@until", "value": 939}]


def test_a_change_between_pages_is_read_by_the_next_run(cosmos):
    # Copilot's case: A is read on an early page, then A changes and B is written before a later
    # page. Bounded by the service's clock when the read began, the run's watermark stays below
    # both, so the next run reads A's change.
    container = cosmos.containers["orders"]
    container.now_ms = [200_000]
    container.documents = [_document("A", 100, v=1), _document("C", 101, v=1)]

    def writes():
        container.between_pages = None
        container.documents[0].update(_ts=205, v=2)
        container.documents.append(_document("B", 206, v=1))

    container.between_pages = writes
    first = _rows(_source(), state={"cursor_column": "_ts", "cursor_value": None, "inclusive": True})
    assert [(r["id"], r["_ts"]) for r in first] == [("A", 100), ("C", 101)]
    watermark = max(r["_ts"] for r in first)

    container.now_ms = [300_000]
    second = _rows(_source(), state={"cursor_column": "_ts", "cursor_value": watermark, "inclusive": True})
    assert sorted((r["id"], r["v"]) for r in second) == [("A", 2), ("B", 1), ("C", 1)]


def test_a_full_read_isnt_bounded_by_the_clock(cosmos):
    container = cosmos.containers["orders"]
    container.now_ms = [0]
    container.documents = [_document("1", 5)]
    assert [r["id"] for r in _rows(_source())] == ["1"]


def test_a_service_that_gives_no_time_fails_the_read_to_be_retried(cosmos):
    cosmos.containers["orders"].now_ms = []
    with pytest.raises(ConnectionError, match="didn't give its time") as exc:
        _rows(_source(), state={"cursor_column": "_ts", "cursor_value": None})
    assert not isinstance(exc.value, PipelineConfigError)


def test_a_first_incremental_read_reads_everything(cosmos):
    cosmos.containers["orders"].documents = [_document("1", 1), _document("2", 2)]
    rows = _rows(_source(), state={"cursor_column": "_ts", "cursor_value": None, "inclusive": True})
    assert [r["id"] for r in rows] == ["1", "2"]


def test_an_incremental_read_follows_only_ts(cosmos):
    with pytest.raises(PipelineConfigError, match="only by _ts"):
        _rows(_source(), state={"cursor_column": "qty", "cursor_value": 1})


def test_a_document_with_a_property_the_newest_ones_dont_have_is_refused(cosmos, monkeypatch):
    monkeypatch.setattr(azure_cosmos, "_SAMPLE_DOCUMENTS", 1)
    cosmos.containers["orders"].documents = [_document("old", 1, rare=1), _document("new", 2)]
    with pytest.raises(PipelineConfigError, match=r"Document old .* \(rare\)"):
        _rows(_source())


def test_a_column_list_reads_only_its_columns_whatever_else_documents_hold(cosmos, monkeypatch):
    monkeypatch.setattr(azure_cosmos, "_SAMPLE_DOCUMENTS", 1)
    cosmos.containers["orders"].documents = [_document("old", 1, qty=1, rare=1), _document("new", 2, qty=2)]
    source = _source()
    source.copied_columns = ["_partition_key", "id", "qty"]
    rows = _rows(source)
    assert [r["qty"] for r in rows] == [1, 2] and all("rare" not in r and "region" not in r for r in rows)


def test_a_value_that_doesnt_fit_its_sampled_type_is_refused_naming_it(cosmos, monkeypatch):
    monkeypatch.setattr(azure_cosmos, "_SAMPLE_DOCUMENTS", 1)
    cosmos.containers["orders"].documents = [_document("old", 1, qty="many"), _document("new", 2, qty=2)]
    with pytest.raises(PipelineConfigError, match=r"Document old .*qty holds text.*bigint") as refused:
        _rows(_source())
    # The message is the line alerts send out (#257): the kind of value, never the value.
    assert "many" not in str(refused.value)


def test_a_canceled_read_stops_at_the_next_document(cosmos):
    cosmos.containers["orders"].documents = [_document("1", 1), _document("2", 2)]
    source = _source()
    rows = source.extract("orders", None)
    next(rows)
    source.cancel()
    with pytest.raises(RuntimeError, match="canceled"):
        next(rows)


def test_a_refusal_mid_read_is_retried(cosmos):
    container = cosmos.containers["orders"]

    def throttled(**kwargs):
        raise CosmosHttpResponseError(status_code=429, message="Request rate is large")

    source = _source()
    source.discover("orders")
    container.query_items = throttled
    with pytest.raises(ConnectionError, match="HTTP 429") as exc:
        _rows(source)
    assert not isinstance(exc.value, PipelineConfigError)


# --- the pipeline's checks --------------------------------------------------------------------


def _pipeline(key, strategy=ReadStrategy.FULL_LOAD, cursor=None, cap=None):
    return SimpleNamespace(
        stream="orders",
        primary_key_columns=key,
        read_strategy=strategy,
        write_mode=WriteMode.MERGE,
        read_config={"cursor_column": cursor} if cursor else {},
        max_rows_per_run=cap,
    )


def test_the_partition_key_and_id_are_a_key_and_the_id_alone_is_not(cosmos):
    source = _source()
    schema = source.discover("orders")
    validate_source_stream(_pipeline(["_partition_key", "id"]), source, schema)
    with pytest.raises(PipelineConfigError, match="no unique key"):
        validate_source_stream(_pipeline(["id"]), source, schema)


def test_the_id_alone_is_a_key_in_a_container_partitioned_by_it(cosmos):
    cosmos.containers["orders"] = FakeContainer("orders", ["/id"])
    source = _source()
    validate_source_stream(_pipeline(["id"]), source, source.discover("orders"))


def test_an_incremental_pipeline_follows_ts_and_no_other_property(cosmos):
    cosmos.containers["orders"].documents = [_document("1", 1, qty=1)]
    source = _source()
    schema = source.discover("orders")
    validate_source_stream(_pipeline(["_partition_key", "id"], ReadStrategy.INCREMENTAL, "_ts"), source, schema)
    with pytest.raises(PipelineConfigError, match="only by _ts"):
        validate_source_stream(_pipeline(["_partition_key", "id"], ReadStrategy.INCREMENTAL, "qty"), source, schema)


def test_a_read_cant_be_capped_at_a_number_of_documents():
    with pytest.raises(PipelineConfigError, match="Azure Cosmos DB can't stop a read at a number of rows"):
        validate_row_cap(
            _pipeline(["_partition_key", "id"], ReadStrategy.INCREMENTAL, "_ts", cap=100), AzureCosmosSource()
        )


# The change feed (CDC) ---------------------------------------------------------------------------


def _feed_state(checkpoint=None, parts=False):
    return {
        "slot": "dr_slot_x",
        "lsn": None,
        "table": "orders",
        "checkpoint": checkpoint,
        "key_columns": ["id"],
        "parts": parts,
    }


def _changes(checkpoint=None, options=None, stream="orders", parts=False):
    source = _source(options=options)
    records = list(source.extract(stream, read_of(_feed_state(checkpoint, parts))))
    return records, source.checkpoint(), source.extracted_full_snapshot()


def test_cdc_is_offered_and_its_changes_carry_no_deletes():
    assert ReadStrategy.CDC in AzureCosmosSource.supported_strategies
    assert AzureCosmosSource.change_read_deletes is False
    assert AzureCosmosSource.cdc_prerequisites == []


def test_a_first_change_read_takes_every_document_then_only_what_changed(cosmos):
    orders = cosmos.containers["orders"]
    orders.ranges = 3
    orders.documents.extend(_document(str(n), 1_790_000_000 + n, pk=f"r{n}", total=n) for n in range(7))

    records, place, full = _changes()

    assert sorted(r.data["id"] for r in records) == [str(n) for n in range(7)]
    assert {r.operation for r in records} == {Operation.INSERT}
    assert full is True
    assert place["container"] == "rid-orders"
    # A reader for each range, from the beginning, and a place for each.
    assert sorted(c["feed_range"]["Range"]["min"] for c in orders.feed_calls) == ["0", "1", "2"]
    assert all(c["start_time"] == "Beginning" and c["continuation"] is None for c in orders.feed_calls)
    assert len(place["ranges"]) == 3 and "continuation" not in place

    orders.documents[:] = [d for d in orders.documents if d["id"] != "3"]
    orders.documents.append(_document("3", 1_790_000_100, pk="r3", total=30))
    orders.documents.append(_document("9", 1_790_000_101, pk="r9", total=9))

    records, later, full = _changes(place)

    assert sorted((r.data["id"], r.data["total"]) for r in records) == [("3", 30), ("9", 9)]
    assert full is False
    assert sorted(c["continuation"] for c in orders.feed_calls[3:]) == sorted(place["ranges"])
    assert all(c["start_time"] is None and c["feed_range"] is None for c in orders.feed_calls[3:])
    assert _changes(later)[0] == []


def test_a_change_reads_rows_are_a_full_reads(cosmos):
    # The feed's own _lsn is no column, so a container typed by its properties reads the same.
    orders = cosmos.containers["orders"]
    orders.documents.extend(_document(str(n), 1_790_000_000 + n, total=n) for n in range(3))

    changed = [r.data for r in _changes()[0]]

    assert changed == _rows(_source())
    assert "_lsn" not in changed[0]
    payload = _changes(options={"json_columns": "payload"})[0][0].data["payload"]
    assert "_lsn" not in json.loads(payload)


def test_a_container_written_faster_than_it_is_read_stops_once_every_range_is_past_the_start(cosmos, mocker):
    orders = cosmos.containers["orders"]
    orders.ranges = 2
    started = 1_790_000_500
    mocker.patch.object(azure_cosmos, "_clock", return_value=started)
    orders.documents.extend(_document(f"old{n}", started - 10, pk=f"r{n}") for n in range(6))
    written = iter(range(1000))

    def write():
        n = next(written)
        orders.documents.append(_document(f"new{n}", started + 1 + n, pk=f"r{n}"))

    orders.between_feed_pages = write

    records, place, _ = _changes(options={"page_size": 2})

    ids = [r.data["id"] for r in records]
    assert {f"old{n}" for n in range(6)} <= set(ids)
    assert len(ids) < 40
    # What it left is the next run's, from exactly where it stopped.
    orders.between_feed_pages = None
    rest = [r.data["id"] for r in _changes(place, options={"page_size": 2})[0]]
    assert not set(rest) & set(ids)
    assert set(ids) | set(rest) == {d["id"] for d in orders.documents}


def test_a_container_made_again_under_the_name_is_read_from_its_beginning(cosmos):
    orders = cosmos.containers["orders"]
    orders.documents.append(_document("1", 1_790_000_000))
    _, place, _ = _changes()
    orders.rid = "rid-another"

    records, later, full = _changes(place)

    assert [r.data["id"] for r in records] == ["1"]
    assert full is True
    assert later["container"] == "rid-another"
    assert orders.feed_calls[-1]["start_time"] == "Beginning" and orders.feed_calls[-1]["continuation"] is None


def test_a_saved_place_the_sdk_cant_read_is_a_configuration_error(cosmos):
    cosmos.containers["orders"].documents.append(_document("1", 1_790_000_000))

    with pytest.raises(PipelineConfigError, match="restart the pipeline from the beginning"):
        _changes({"container": "rid-orders", "continuation": "not a token"})
    with pytest.raises(PipelineConfigError, match="restart the pipeline from the beginning"):
        _changes({"container": "rid-orders", "ranges": [_changes()[1]["ranges"][0], "not a token"]})


def _whole_container_place(orders):
    # As a run saved it before ranges were read at once: one token for every range.
    return {"container": orders.rid, "continuation": orders._token([[n, 0] for n in range(orders.ranges)])}


def test_each_reader_has_a_client_of_its_own_and_none_outlives_the_read(cosmos):
    orders = cosmos.containers["orders"]
    orders.ranges = 6
    orders.documents.extend(_document(str(n), 1_790_000_000 + n, pk=f"r{n}", total=n) for n in range(40))

    records, place, _ = _changes(options={"page_size": 3, "feed_readers": 2})

    assert sorted(r.data["id"] for r in records) == sorted(str(n) for n in range(40))
    assert len(place["ranges"]) == 6
    # The connection's client, and one for each of the two readers, whatever the ranges.
    assert len(cosmos.made) == 3 and cosmos.made[1:] == [cosmos.made[0]] * 2
    assert [c.closed for c in cosmos.others] == [True, True]
    assert not [t for t in threading.enumerate() if t.name.startswith("cosmos-feed")]


def test_one_reader_goes_through_the_ranges_in_turn_on_the_connections_client(cosmos):
    orders = cosmos.containers["orders"]
    orders.ranges = 3
    orders.documents.extend(_document(str(n), 1_790_000_000 + n, pk=f"r{n}") for n in range(9))

    records, place, _ = _changes(options={"feed_readers": 1})

    assert len(records) == 9 and len(place["ranges"]) == 3
    assert len(cosmos.made) == 1


def test_a_keys_changes_arrive_in_the_order_they_were_made(cosmos):
    # A key lives in one range, read by one reader a whole page at a time: the last change is last.
    orders = cosmos.containers["orders"]
    orders.ranges = 4
    for version in range(5):
        orders.documents.extend(
            _document(str(n), 1_790_000_000 + version, pk=f"r{n}", total=version) for n in range(12)
        )

    records, _, _ = _changes(options={"page_size": 2})

    last = {}
    for record in records:
        assert record.data["total"] >= last.get(record.data["id"], 0)
        last[record.data["id"]] = record.data["total"]
    assert set(last.values()) == {4} and len(last) == 12


def test_a_place_saved_as_one_token_is_read_by_one_reader_and_saved_as_it_was_found(cosmos):
    orders = cosmos.containers["orders"]
    orders.ranges = 3
    orders.documents.extend(_document(str(n), 1_790_000_000 + n, pk=f"r{n}") for n in range(7))

    records, place, full = _changes(_whole_container_place(orders))

    assert sorted(r.data["id"] for r in records) == [str(n) for n in range(7)]
    assert full is False
    assert len(place["ranges"]) == 1 and len(cosmos.made) == 1
    assert azure_cosmos._spans(place["ranges"][0]) == 3
    assert _changes(place)[0] == []


def test_a_token_following_several_ranges_stops_only_once_each_is_past_the_start(cosmos, mocker):
    # One token's ranges are asked in turn: a page changed since the run began, from one of
    # them, says nothing of the others, whose older documents are still to come.
    orders = cosmos.containers["orders"]
    orders.ranges = 3
    started = 1_790_000_500
    mocker.patch.object(azure_cosmos, "_clock", return_value=started)
    by_range = {n: f"r{k}" for k in range(40) for n in [zlib.crc32(f"r{k}".encode()) % 3]}
    orders.documents.extend(_document(f"new{n}", started + 1 + n, pk=by_range[0]) for n in range(2))
    orders.documents.extend(_document(f"old{n}", started - 10, pk=by_range[1]) for n in range(4))
    written = iter(range(1000))
    orders.between_feed_pages = lambda: orders.documents.append(
        _document(f"later{next(written)}", started + 50, pk=by_range[0])
    )

    records, _, _ = _changes(_whole_container_place(orders), options={"page_size": 2})

    ids = {r.data["id"] for r in records}
    assert {f"old{n}" for n in range(4)} <= ids
    assert len(ids) < 40


def test_a_range_that_fails_fails_the_run_and_saves_no_place(cosmos, mocker):
    orders = cosmos.containers["orders"]
    orders.ranges = 3
    orders.documents.extend(_document(str(n), 1_790_000_000 + n, pk=f"r{n}") for n in range(30))
    feed = orders.query_items_change_feed

    def refuse_one(connection, **asked):
        if asked["feed_range"]["Range"]["min"] == "1":
            raise CosmosHttpResponseError(status_code=429, message="Request rate is large")
        return feed(connection, **asked)

    mocker.patch.object(orders, "query_items_change_feed", side_effect=refuse_one)
    source = _source(options={"page_size": 2})

    with pytest.raises(ConnectionError, match="HTTP 429"):
        list(source.extract("orders", read_of(_feed_state())))
    assert source.checkpoint() is None
    assert not [t for t in threading.enumerate() if t.name.startswith("cosmos-feed")]


def test_the_ranges_a_token_follows_are_counted_from_the_sdks_own_token():
    # The SDK's token is its own to change: this fails when it no longer holds a place per range.
    from collections import deque

    from azure.cosmos._change_feed.change_feed_start_from import ChangeFeedStartFromInternal
    from azure.cosmos._change_feed.change_feed_state import ChangeFeedStateV2
    from azure.cosmos._change_feed.composite_continuation_token import CompositeContinuationToken
    from azure.cosmos._change_feed.feed_range_composite_continuation_token import FeedRangeCompositeContinuation
    from azure.cosmos._change_feed.feed_range_internal import FeedRangeInternalEpk
    from azure.cosmos._routing.routing_range import Range

    whole = FeedRangeInternalEpk(Range("", "FF", True, False))
    halves = deque(
        CompositeContinuationToken(Range(low, high, True, False), '"7"') for low, high in (("", "80"), ("80", "FF"))
    )
    state = ChangeFeedStateV2(
        container_link="dbs/sales/colls/orders",
        container_rid="rid",
        feed_range=whole,
        change_feed_start_from=ChangeFeedStartFromInternal.from_start_time("Beginning"),
        continuation=FeedRangeCompositeContinuation("rid", whole, halves),
        mode="LatestVersion",
    )
    token = base64.b64encode(json.dumps(state.to_dict()).encode()).decode()

    assert azure_cosmos._spans(token) == 2
    assert azure_cosmos._spans("not a token") == 1 and azure_cosmos._spans(None) == 1


def test_the_ranges_read_at_once_are_a_pipelines_setting_it_can_change_later():
    prop = AzureCosmosSource.read_schema["properties"]["feed_readers"]
    assert (prop["type"], prop["minimum"], prop["maximum"], prop["default"]) == ("integer", 1, 16, 4)
    assert prop["x-editable"] is True
    for wrong in (0, 17, "2"):
        with pytest.raises(PipelineConfigError, match="read options invalid"):
            _source(options={"feed_readers": wrong})


def test_documents_per_run_is_a_pipelines_setting_for_a_cdc_read_it_can_change_later():
    prop = AzureCosmosSource.read_schema["properties"]["documents_per_run"]
    assert (prop["type"], prop["minimum"], prop["maximum"]) == ("integer", 0, 2**31 - 1)
    assert prop["x-editable"] is True and "default" not in prop
    assert AzureCosmosSource.reads_in_parts is True
    for wrong in (-1, 2**31, "2"):
        with pytest.raises(PipelineConfigError, match="read options invalid"):
            _source(options={"documents_per_run": wrong})

    def spec(strategy, cap):
        return SimpleNamespace(
            max_rows_per_run=None, read_strategy=strategy, read_config={"options": {"documents_per_run": cap}}
        )

    validate_row_cap(spec(ReadStrategy.CDC, 500), AzureCosmosSource())
    for strategy in (ReadStrategy.FULL_LOAD, ReadStrategy.INCREMENTAL):
        validate_row_cap(spec(strategy, 0), AzureCosmosSource())
        with pytest.raises(PipelineConfigError, match=f"a {strategy.value} pipeline .* set Documents per run to 0"):
            validate_row_cap(spec(strategy, 500), AzureCosmosSource())


def _capped(orders, options, checkpoint=None):
    # A capped pass, part after part, as the scheduler follows one: each part's ids, its place
    # and whether it said it was a snapshot.
    parts = []
    while True:
        records, checkpoint, full = _changes(checkpoint, options, parts=True)
        parts.append(([r.data["id"] for r in records], checkpoint, full))
        if "resume" not in checkpoint:
            return parts
        assert len(parts) < 100


def test_a_capped_change_read_stops_at_the_page_that_reaches_its_cap_and_the_next_carries_on(cosmos):
    orders = cosmos.containers["orders"]
    orders.ranges = 4
    orders.documents.extend(_document(str(n), 1_790_000_000 + n, pk=f"r{n}") for n in range(60))
    held = {r: sum(1 for _, at, _ in orders._feed() if at == r) for r in range(4)}
    assert all(count > 5 for count in held.values())

    parts = _capped(orders, {"page_size": 2, "feed_readers": 1, "documents_per_run": 5})

    ids, place, full = parts[0]
    # Three pages of two: the cap is reached inside the third, which is handed on whole.
    assert len(ids) == 6 and full is False
    # A place for every range: the one read from has the SDK's token, and the three never asked
    # keep the feed range they are read from the beginning of.
    assert place["container"] == "rid-orders" and len(place["ranges"]) == 4
    assert isinstance(place["ranges"][0], str)
    assert place["ranges"][1:] == [{"Range": {"min": str(n), "max": str(n + 1)}} for n in (1, 2, 3)]
    assert place["resume"] == {"range": 1}
    json.dumps(place)
    # Every document once, over the parts, and only the last reads to the feed's end.
    read = [id for ids, _, _ in parts for id in ids]
    assert sorted(read) == sorted(str(n) for n in range(60))
    assert all(5 <= len(ids) <= 6 for ids, _, _ in parts[:-1])
    assert all("resume" in place and full is False for _, place, full in parts[:-1])
    assert all(isinstance(token, str) for token in parts[-1][1]["ranges"])
    assert _changes(parts[-1][1], parts=True)[0] == []


def test_a_capped_part_begins_with_the_range_the_last_one_never_got_to(cosmos):
    orders = cosmos.containers["orders"]
    orders.ranges = 3
    orders.documents.extend(_document(str(n), 1_790_000_000 + n, pk=f"r{n}") for n in range(30))
    options = {"page_size": 2, "feed_readers": 1, "documents_per_run": 2}

    _, place, _ = _changes(options=options, parts=True)
    assert place["resume"] == {"range": 1}
    del orders.feed_calls[:]
    _, later, _ = _changes(place, options, parts=True)

    # Range 1 from its beginning, and neither of the others asked: range 0 waits its turn again.
    assert orders.feed_calls == [{"start_time": "Beginning", "continuation": None, "feed_range": place["ranges"][1]}]
    assert later["ranges"][0] == place["ranges"][0] and isinstance(later["ranges"][1], str)
    assert later["resume"] == {"range": 2}


def test_a_capped_part_says_whether_it_began_where_the_last_stopped(cosmos):
    orders = cosmos.containers["orders"]
    orders.documents.extend(_document(str(n), 1_790_000_000 + n) for n in range(9))
    options = {"page_size": 2, "documents_per_run": 2}

    def part(checkpoint):
        source = _source(options=options)
        list(source.extract("orders", read_of(_feed_state(checkpoint, parts=True))))
        return source.checkpoint(), source.resume_position()

    place, first = part(None)
    assert first == {"carried_on": False}
    assert part(place)[1] == {"carried_on": True}
    # A container made again under the name: its place isn't taken, and a new pass begins.
    orders.rid = "rid-again"
    assert part(place)[1] == {"carried_on": False}


def test_readers_at_once_share_one_cap_and_pass_it_by_less_than_a_page_each(cosmos):
    orders = cosmos.containers["orders"]
    orders.ranges = 6
    orders.documents.extend(_document(str(n), 1_790_000_000 + n, pk=f"r{n}") for n in range(120))

    parts = _capped(orders, {"page_size": 3, "feed_readers": 3, "documents_per_run": 20})

    read = [id for ids, _, _ in parts for id in ids]
    assert sorted(read) == sorted(str(n) for n in range(120))
    # One cap between the readers, not one each: every part that stopped early read at least
    # the cap and less than a page a reader past it.
    assert len(parts) >= 5
    assert all(20 <= len(ids) < 20 + 3 * 3 for ids, _, _ in parts[:-1])
    assert not [t for t in threading.enumerate() if t.name.startswith("cosmos-feed")]


def test_a_cap_that_the_feeds_end_meets_exactly_is_followed_by_a_part_that_reads_nothing(cosmos):
    orders = cosmos.containers["orders"]
    orders.documents.extend(_document(str(n), 1_790_000_000 + n) for n in range(4))

    parts = _capped(orders, {"page_size": 2, "documents_per_run": 4})

    assert [len(ids) for ids, _, _ in parts] == [4, 0]


def test_a_first_capped_read_that_reaches_the_end_is_a_snapshot(cosmos):
    orders = cosmos.containers["orders"]
    orders.documents.extend(_document(str(n), 1_790_000_000 + n) for n in range(3))

    records, place, full = _changes(options={"documents_per_run": 10}, parts=True)

    assert len(records) == 3 and full is True and "resume" not in place


def test_a_read_that_must_reach_the_end_ignores_the_cap(cosmos):
    # A refill's read has no parts: the merge that clears it needs every document.
    orders = cosmos.containers["orders"]
    orders.ranges = 3
    orders.documents.extend(_document(str(n), 1_790_000_000 + n, pk=f"r{n}") for n in range(30))

    records, place, full = _changes(options={"page_size": 2, "documents_per_run": 2})

    assert len(records) == 30 and full is True and "resume" not in place


def test_a_cap_taken_off_mid_pass_reads_the_rest_from_the_places_saved(cosmos):
    orders = cosmos.containers["orders"]
    orders.ranges = 3
    orders.documents.extend(_document(str(n), 1_790_000_000 + n, pk=f"r{n}") for n in range(30))
    first, place, _ = _changes(options={"page_size": 2, "feed_readers": 1, "documents_per_run": 2}, parts=True)

    rest, later, full = _changes(place, {"documents_per_run": 0}, parts=True)

    assert sorted([r.data["id"] for r in first + rest]) == sorted(str(n) for n in range(30))
    assert full is False and "resume" not in later and all(isinstance(t, str) for t in later["ranges"])


def test_a_canceled_change_read_saves_no_place(cosmos):
    orders = cosmos.containers["orders"]
    orders.documents.extend(_document(str(n), 1_790_000_000 + n) for n in range(3))
    source = _source()
    reading = source.extract("orders", read_of(_feed_state()))
    next(reading)
    source.cancel()

    with pytest.raises(RuntimeError, match="canceled"):
        next(reading)
    assert source.checkpoint() is None


def test_a_refused_change_read_is_retried_and_names_no_key(cosmos, mocker):
    orders = cosmos.containers["orders"]
    refusal = CosmosHttpResponseError(status_code=429, message="Request rate is large")
    mocker.patch.object(orders, "query_items_change_feed", side_effect=refusal)

    with pytest.raises(ConnectionError, match="HTTP 429") as raised:
        _changes()
    assert KEY not in str(raised.value)


# What the container says of its size ---------------------------------------------------------------


def test_a_run_keeps_the_containers_size_from_the_read_it_already_makes(cosmos):
    orders = cosmos.containers["orders"]
    orders.documents.append(_document("1", 1_790_000_000))
    orders.usage = "documentsCount=150530;documentsSize=3803113;collectionSize=4100200;functions=0"
    orders.statistics = [
        {"id": "0", "sizeInKB": 1410184, "documentCount": 42807, "partitionKeys": []},
        {
            "id": "1",
            "sizeInKB": 3803113,
            "documentCount": 107723,
            "partitionKeys": [
                {"partitionKey": ["4009696"], "sizeInKB": 2731654},
                {"partitionKey": ["4004207"], "sizeInKB": 1293163},
            ],
        },
    ]
    source = _source()

    _rows(source)

    assert source.source_stats() == {
        "documents": 150530,
        "documents_kb": 3803113,
        "size_kb": 4100200,
        "partitions": [
            {"id": "0", "documents": 42807, "size_kb": 1410184},
            {"id": "1", "documents": 107723, "size_kb": 3803113, "largest_key_kb": 2731654},
        ],
    }
    # One read of the container, the one that gives its partition key, and it carries both asks.
    assert orders.reads == [{"statistics": True, "quota": True}]
    # A partition key's values are a row's: none is kept.
    assert "4009696" not in json.dumps(source.source_stats())


def test_a_container_that_gives_no_ranges_keeps_its_usage_alone(cosmos):
    cosmos.containers["orders"].usage = "documentsCount=5;documentsSize=0;collectionSize=80;documents=0"
    source = _source()

    _rows(source)

    assert source.source_stats() == {"documents": 5, "documents_kb": 0, "size_kb": 80}


@pytest.mark.parametrize("usage", ["", "nonsense", "documentsCount=-1", "documentsCount=many;collectionSize="])
def test_a_usage_header_that_cant_be_read_is_no_statistics_and_no_failure(cosmos, usage):
    cosmos.containers["orders"].usage = usage
    source = _source()

    assert _rows(source) == []
    assert source.source_stats() is None


@pytest.mark.parametrize("mode", [DiscoveryMode.SAMPLE, DiscoveryMode.SAVED])
def test_setting_a_pipeline_up_asks_for_no_statistics(cosmos, mode):
    source = _source()
    source.discovery_mode = mode

    source.discover("orders")

    assert cosmos.containers["orders"].reads == [{"statistics": None, "quota": None}]
    assert source.source_stats() is None


def test_the_page_size_is_a_pipelines_setting_it_can_change_later():
    prop = AzureCosmosSource.read_schema["properties"]["page_size"]
    assert (prop["type"], prop["minimum"], prop["maximum"], prop["default"]) == ("integer", 1, 1000, 1000)
    assert prop["x-editable"] is True
    assert "page_size" not in AzureCosmosSource.config_schema["properties"]
    for wrong in (0, 1001, "25", 2.5):
        with pytest.raises(PipelineConfigError, match="read options invalid"):
            _source(options={"page_size": wrong})


@pytest.mark.parametrize(("options", "asked"), [(None, 1000), ({}, 1000), ({"page_size": 25}, 25)])
def test_every_read_asks_for_the_pipelines_documents_per_request(cosmos, options, asked):
    orders = cosmos.containers["orders"]
    orders.documents.append(_document("1", 1_790_000_000))

    source = _source(options=options)
    source.discover("orders")
    _rows(source)
    list(source.extract("orders", read_of(_feed_state(None))))

    assert orders.page_sizes == [asked, asked, asked]


def test_a_run_keeps_the_request_units_its_reads_were_charged(cosmos):
    orders = cosmos.containers["orders"]
    orders.ranges = 2
    orders.documents.extend(_document(str(n), 1_790_000_000 + n, pk=f"r{n}") for n in range(5))

    source = _source(options={"page_size": 2})
    source.discovery_mode = DiscoveryMode.RUN
    records = list(source.extract("orders", read_of(_feed_state(None))))

    assert len(records) == 5
    stats = source.source_stats()
    # Every request's charge, the ones that held nothing included.
    assert orders.feed_requests > 3
    assert stats["request_units"] == 1.5 * orders.feed_requests


def test_the_charge_counts_the_containers_read_and_the_clock_query(cosmos):
    orders = cosmos.containers["orders"]
    orders.read_charge, orders.clock_charge = "1", "2.79"
    orders.documents.append(_document("1", 1_790_000_000))

    source = _source()
    source.discovery_mode = DiscoveryMode.RUN
    _rows(source, state={"cursor_column": "_ts", "cursor_value": None})

    assert source.source_stats()["request_units"] == 3.79


@pytest.mark.parametrize(
    "sub_status, error", [(1002, ConnectionError), (1013, ConnectionError), (0, PipelineConfigError)]
)
def test_a_404_that_passes_is_retried(sub_status, error):
    refusal = CosmosHttpResponseError(status_code=404, message="Not found")
    refusal.sub_status = sub_status
    with pytest.raises(error):
        with azure_cosmos._requests("the container sales/orders"):
            raise refusal


def test_half_a_character_in_a_document_names_the_container(cosmos):
    cosmos.containers["orders"].documents = [_document("1", 1, note=json.loads('"\\ud83d"'))]
    for options in ({"json_columns": "payload"}, None):
        with pytest.raises(PipelineConfigError, match="half of a character") as refused:
            _rows(_source(options=options))
        assert "sales/orders" in str(refused.value)
