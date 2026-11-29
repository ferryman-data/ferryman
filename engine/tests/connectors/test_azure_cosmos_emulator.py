import uuid

import pytest
from azure.cosmos import CosmosClient, PartitionKey

from ferryman.connectors.endpoints import Endpoint
from ferryman.connectors.sources import azure_cosmos
from ferryman.connectors.sources.azure_cosmos import AzureCosmosSource
from ferryman.connectors.validation import apply_read_options
from ferryman.enums import Operation
from ferryman.errors import PipelineConfigError
from tests.connectors.conftest import COSMOS_EMULATOR_KEY

# The Cosmos DB source's change feed read against Microsoft's emulator (the `cosmos_emulator`
# fixture): the feed's pages, its continuation token and what it leaves out, as Microsoft's code
# answers them. test_azure_cosmos.py's FakeClient answers as the connector expects. The emulator
# has one partition key range and no "all versions and deletes" mode: a container split in several
# ranges stays with the fake.

DATABASE = "sales"


@pytest.fixture
def account(cosmos_emulator, mocker):
    # A database of its own, and the connector's client pointed at the emulator: the requests
    # are the SDK's own, made as the connector makes them.
    def make(url, credential):
        return CosmosClient(cosmos_emulator, credential, enable_endpoint_discovery=False)

    mocker.patch.object(azure_cosmos, "check_endpoint", return_value=Endpoint("192.0.2.20", False))
    mocker.patch.object(azure_cosmos, "_client", side_effect=make)
    with CosmosClient(cosmos_emulator, COSMOS_EMULATOR_KEY, enable_endpoint_discovery=False) as client:
        database = client.create_database(f"{DATABASE}-{uuid.uuid4().hex[:8]}")
        try:
            yield database
        finally:
            client.delete_database(database.id)


def _orders(account, name="orders"):
    return account.create_container(name, partition_key=PartitionKey(path="/region"))


def _source(account, **options) -> AzureCosmosSource:
    source = AzureCosmosSource()
    apply_read_options(source, {"options": {"json_columns": "payload", **options}})
    source.connect({"account": "contoso-orders", "database": account.id, "key": COSMOS_EMULATOR_KEY})
    return source


def _changes(account, checkpoint=None, stream="orders", **options):
    source = _source(account, **options)
    try:
        state = {"slot": "dr_slot_x", "lsn": None, "table": stream, "checkpoint": checkpoint, "key_columns": ["id"]}
        records = list(source.extract(stream, state))
        return records, source.checkpoint(), source.extracted_full_snapshot()
    finally:
        source.close()


def _ids(records):
    return sorted(r.data["id"] for r in records)


def test_a_first_run_reads_every_document_and_the_next_only_what_changed(account):
    orders = _orders(account)
    for number in range(5):
        orders.upsert_item({"id": str(number), "region": "eu" if number % 2 else "us", "total": number})

    records, place, full = _changes(account)

    assert _ids(records) == ["0", "1", "2", "3", "4"]
    assert {r.operation for r in records} == {Operation.INSERT}
    assert full is True
    assert place is not None and place["continuation"]

    orders.upsert_item({"id": "1", "region": "eu", "total": 100})
    orders.upsert_item({"id": "9", "region": "us", "total": 9})

    records, later, full = _changes(account, place)

    assert _ids(records) == ["1", "9"]
    assert full is False
    assert later["continuation"] != place["continuation"]
    assert _changes(account, later)[0] == []


def test_a_deleted_document_is_never_heard_of(account):
    orders = _orders(account)
    orders.upsert_item({"id": "1", "region": "eu"})
    orders.upsert_item({"id": "2", "region": "eu"})
    _, place, _ = _changes(account)

    orders.delete_item("1", partition_key="eu")

    records, _, _ = _changes(account, place)
    assert records == []
    assert _ids(_changes(account)[0]) == ["2"]


def test_an_empty_container_saves_a_place_the_next_run_reads_from(account):
    orders = _orders(account)

    records, place, full = _changes(account)

    assert records == [] and full is True
    assert place is not None and place["continuation"]
    orders.upsert_item({"id": "1", "region": "eu"})
    assert _ids(_changes(account, place)[0]) == ["1"]


def test_a_run_that_stops_between_pages_saves_exactly_what_it_read(account, mocker):
    orders = _orders(account)
    for number in range(5):
        orders.upsert_item({"id": str(number), "region": "eu"})
    # Every document counts as changed since the run began, so each run stops after one page.
    mocker.patch.object(azure_cosmos, "_clock", return_value=0)

    seen, place = [], None
    for _ in range(3):
        records, place, _ = _changes(account, place, page_size=2)
        assert 1 <= len(records) <= 2
        seen += [r.data["id"] for r in records]

    assert sorted(seen) == ["0", "1", "2", "3", "4"]
    assert _changes(account, place)[0] == []


def test_a_container_made_again_is_read_from_its_beginning(account):
    orders = _orders(account)
    orders.upsert_item({"id": "old", "region": "eu"})
    _, place, _ = _changes(account)

    account.delete_container("orders")
    orders = _orders(account)
    orders.upsert_item({"id": "new", "region": "eu"})

    records, later, full = _changes(account, place)
    assert _ids(records) == ["new"]
    assert full is True
    assert later["container"] != place["container"]


def test_a_place_that_is_no_token_is_a_configuration_error(account):
    orders = _orders(account)
    orders.upsert_item({"id": "1", "region": "eu"})
    _, place, _ = _changes(account)

    with pytest.raises(PipelineConfigError, match="restart the pipeline from the beginning"):
        _changes(account, {**place, "continuation": "not a token"})


def test_a_run_reads_the_containers_usage_with_its_properties(account):
    # The emulator answers the usage header and no partition key range statistics.
    orders = _orders(account)
    for number in range(4):
        orders.upsert_item({"id": str(number), "region": "eu"})
    source = _source(account)
    try:
        assert len(list(source.extract("orders", None))) == 4
        stats = source.source_stats()
    finally:
        source.close()

    assert stats is not None
    assert stats["documents"] == 4
    assert stats["size_kb"] >= 0 and stats["documents_kb"] >= 0


def test_the_sdk_reports_each_requests_charge_and_keeps_to_the_page_size(account):
    orders = _orders(account)
    for number in range(5):
        orders.upsert_item({"id": str(number), "region": "eu"})

    charges = {}
    for size in (1000, 2):
        feed, query = _source(account, page_size=size), _source(account, page_size=size)
        try:
            state = {"slot": "dr_slot_x", "lsn": None, "table": "orders", "checkpoint": None, "key_columns": ["id"]}
            assert len(list(feed.extract("orders", state))) == 5
            assert len(list(query.extract("orders", None))) == 5
            charges[size] = (feed.source_stats()["request_units"], query.source_stats()["request_units"])
        finally:
            feed.close()
            query.close()

    # More requests for the same documents: each is charged, so the total is no smaller.
    assert all(charge > 0 for pair in charges.values() for charge in pair)
    assert charges[2][0] >= charges[1000][0] and charges[2][1] >= charges[1000][1]
    print("request units (feed, query) by page size:", charges)
