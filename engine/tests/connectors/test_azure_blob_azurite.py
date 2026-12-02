import io
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from ferryman.connectors import object_store
from ferryman.connectors.endpoints import Endpoint
from ferryman.connectors.sources import azure_blob
from ferryman.connectors.sources.azure_blob import AzureBlobSource
from ferryman.connectors.validation import checked_read_options
from ferryman.errors import PipelineConfigError
from tests.reads import read_of

# The Blob Storage connector's own requests against Azurite, Microsoft's emulator (the `azurite`
# fixture): its SAS checked, its listings, errors and conditional reads as Microsoft's code
# answers them. test_azure_blob.py's FakeStorage answers as the connector expects. Azurite has no
# hierarchical namespace, change feed or access tiers, and ignores List Blobs' startFrom: those
# stay with the fake.

# Names a URL, a query string or XML can't carry plainly.
ODD_NAMES = [
    "a b.csv",
    "a+b.csv",
    "a%20b.csv",
    "ü ñ/é.csv",
    "q?x#y.csv",
    "amp&eq=.csv",
    "star*'()!.csv",
    "semi;colon,comma@at$dollar:colon.csv",
    'quote"lt<gt>.csv',
    "pipe|caret^brace{}[]`.csv",
    "dbl//x.csv",
]


@pytest.fixture
def container(azurite, mocker):
    # A container of its own, and the connector's pool pointed at Azurite: the requests are the
    # connector's own, sent with the account's host as they would be to Azure, which is how
    # Azurite finds the account.
    import urllib3
    from azure.storage.blob import (
        AccountSasPermissions,
        BlobServiceClient,
        ContainerSasPermissions,
        ResourceTypes,
        generate_account_sas,
        generate_container_sas,
    )

    account, key = azurite.account_name, azurite.account_key
    host, port = azurite.get_container_host_ip(), int(azurite.get_exposed_port(10000))
    name = f"c{uuid.uuid4().hex[:16]}"
    client = BlobServiceClient.from_connection_string(azurite.get_connection_string(), api_version="2023-11-03")
    held = client.create_container(name)
    mocker.patch.object(azure_blob, "check_endpoint", return_value=Endpoint("192.0.2.10", False))
    mocker.patch.object(object_store, "proxied", return_value=False)
    mocker.patch.object(
        object_store,
        "pinned_pool",
        side_effect=lambda host_name, address, **kw: urllib3.HTTPConnectionPool(host, port, **kw),
    )

    def sas(expires=timedelta(hours=1), **permissions) -> str:
        return generate_container_sas(
            account,
            name,
            account_key=key,
            expiry=datetime.now(timezone.utc) + expires,
            permission=ContainerSasPermissions(**(permissions or {"read": True, "list": True})),
        )

    account_sas = generate_account_sas(
        account,
        key,
        resource_types=ResourceTypes(service=True, container=True, object=True),
        permission=AccountSasPermissions(read=True, list=True),
        expiry=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    return SimpleNamespace(
        name=name,
        account=account,
        sas=sas,
        account_sas=account_sas,
        put=lambda blob, body: held.upload_blob(blob, body, overwrite=True),
    )


def _source(container, config=None, options=None) -> AzureBlobSource:
    source = AzureBlobSource(
        read_options=checked_read_options(
            AzureBlobSource, {"options": options if options is not None else {"file_format": "csv"}}
        )
    )
    source.cloud_token = None
    source.renew_cloud_token = None
    source.connect(
        {"account": container.account, "container": container.name, "sas_token": container.sas(), **(config or {})}
    )
    return source


def _rows(source, stream="sales", state=None):
    return [r.data for r in source.extract(stream, read_of(state))]


def test_a_folder_is_listed_and_read_with_a_sas_azurite_accepts(container):
    container.put("sales/a.csv", b"id,name\n1,a\n")
    container.put("sales/b.csv", b"id,name\n2,b\n")
    container.put("other/c.csv", b"id,name\n9,z\n")
    assert sorted((r["id"], r["name"], r["_file"]) for r in _rows(_source(container))) == [
        ("1", "a", "sales/a.csv"),
        ("2", "b", "sales/b.csv"),
    ]


def test_names_a_url_cant_carry_plainly_are_listed_read_and_found_by_name(container):
    for i, name in enumerate(ODD_NAMES):
        container.put(f"sales/{name}", f"id\n{i}\n".encode())
    source = _source(container)
    assert sorted((r["_file"], r["id"]) for r in _rows(source)) == sorted(
        (f"sales/{name}", str(i)) for i, name in enumerate(ODD_NAMES)
    )
    service = source._service
    for name in ODD_NAMES:
        found = service.properties(container.name, f"sales/{name}")
        assert found is not None and found.size > 0, name
        assert service.get_range(container.name, found, 0, 1) == b"id", name
        assert service.has_blobs(container.name, f"sales/{name[:3]}"), name
    assert service.properties(container.name, "sales/none.csv") is None


def test_a_listing_longer_than_a_page_is_whole_one_request_after_another_and_in_ranges(container):
    # Azurite ignores startFrom, so every range lists from the top: the worst a store's order can
    # do to a listing in ranges, which must still come back whole, each name once.
    names = [f"sales/day {i:05d}+.csv" for i in range(5200)]
    with ThreadPoolExecutor(16) as pool:
        list(pool.map(lambda name: container.put(name, b"id\n1\n"), names))
    service = _source(container)._service
    listed, started = service.blobs(container.name, "sales/")
    assert [b.name for b in listed] == names and isinstance(started, datetime)
    ranged, _ = service.blobs(container.name, "sales/", ranges=4)
    assert [b.name for b in ranged] == names
    assert len(service.blobs(container.name, "sales/", limit=75)[0]) == 75


def test_the_folder_picker_lists_one_level(container):
    for name in ("sales/2026/a.csv", "sales/2027/b.csv", "sales/ü ñ/c.csv", "sales/top.csv", "raw/x.csv"):
        container.put(name, b"id\n1\n")
    service = _source(container)._service
    assert service.level(container.name, "", 100) == (["raw", "sales"], False)
    assert service.level(container.name, "sales/", 100) == (["sales/2026", "sales/2027", "sales/ü ñ"], False)
    assert service.level(container.name, "sales/", 2)[1] is True


def test_parquet_is_read_by_ranges(container):
    import pyarrow as pa
    import pyarrow.parquet as pq

    out = io.BytesIO()
    pq.write_table(pa.table({"id": list(range(5000)), "name": [f"n{i}" for i in range(5000)]}), out)
    container.put("sales/a.parquet", out.getvalue())
    rows = _rows(_source(container, options={"file_format": "parquet"}))
    assert [r["id"] for r in rows] == list(range(5000))


def test_a_file_overwritten_between_the_listing_and_the_read_fails_the_try(container):
    container.put("sales/a.csv", b"id\n1\n")
    source = _source(container)
    source.discover("sales")
    container.put("sales/a.csv", b"id\n2\n")
    with pytest.raises(ConnectionError, match="changed while it was read"):
        _rows(source)


def test_a_sas_azurite_refuses_is_retried_and_its_signature_is_in_no_message(container):
    expired = container.sas(expires=-timedelta(hours=1))
    tampered = container.sas()[:-8] + "AAAAAAA%3D"
    for sas in (expired, tampered):
        with pytest.raises(ConnectionError, match="refused the request") as caught:
            _source(container, {"sas_token": sas})
        assert not isinstance(caught.value, PipelineConfigError)
        assert "sig=" not in str(caught.value)


def test_a_sas_that_may_list_but_not_read_fails_at_the_read(container):
    container.put("sales/a.csv", b"id\n1\n")
    with pytest.raises(ConnectionError, match="refused the request") as caught:
        _rows(_source(container, {"sas_token": container.sas(list=True)}))
    assert not isinstance(caught.value, PipelineConfigError)


def test_a_missing_container_is_a_config_error(container):
    with pytest.raises(PipelineConfigError, match="has no container 'no-such-container'"):
        _source(container, {"container": "no-such-container", "sas_token": container.account_sas})


def test_containers_are_listed_with_an_account_sas_and_a_container_s_says_to_name_it(container):
    source = _source(container, {"sas_token": container.account_sas})
    assert container.name in source.list_namespaces()
    with pytest.raises(ConnectionError, match="set Container on the connection"):
        _source(container).list_namespaces()
