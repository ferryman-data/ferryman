import base64

from ferryman.connectors import object_store
from ferryman.connectors.blob import _BlobService
from ferryman.connectors.object_store import FileStore, _tables


def test_a_delta_table_is_each_folder_holding_a_delta_log():
    names = [
        "sales/_delta_log/00000.json",
        "sales/part-0.parquet",
        "a/b/orders/_delta_log/00001.json",
        "_delta_log/00000.json",
        "loose.csv",
        "notes/_delta_logs/x",
    ]
    assert _tables(names) == {"sales", "a/b/orders", ""}


def test_azure_storages_client_is_a_file_store():
    # The base classes reach a store only through FileStore: a method they use that the client
    # lacks would fail only at run time.
    store_methods = {name for name in vars(FileStore) if not name.startswith("_")}
    assert store_methods <= set(dir(_BlobService))


def test_a_proxys_password_is_sent_as_it_is_not_as_the_url_writes_it(monkeypatch):
    monkeypatch.setenv("https_proxy", "http://reader:p%40ss%2Fw%25@proxy.internal:3128")
    pool = object_store.connection_pool("acct.blob.core.windows.net", "192.0.2.10")
    sent = pool.proxy_headers["proxy-authorization"].removeprefix("Basic ")
    assert base64.b64decode(sent) == b"reader:p@ss/w%"
