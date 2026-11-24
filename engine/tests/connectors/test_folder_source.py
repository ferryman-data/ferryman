from ferryman.connectors.folder_source import FolderSource, folder_read_schema
from ferryman.connectors.registry import ConnectorRegistry
from ferryman.connectors.sources.azure_blob import AzureBlobSource


class _Store(FolderSource):
    # A store with no change feed, as S3 is.
    store_name = "A store"
    read_schema = folder_read_schema()

    def connect(self, config: dict) -> None:
        pass

    def _delta_location(self, container: str, folder: str) -> tuple[str, dict]:
        return f"mem://{container}/{folder}", {}


def test_the_base_is_never_a_connector_of_its_own():
    registry = ConnectorRegistry()
    registry.autodiscover()
    assert FolderSource.__abstractmethods__
    assert "azureblob" in registry.list_sources()
    assert all(type(registry.get_source(name)) is not FolderSource for name in registry.list_sources())


def test_only_a_store_with_a_change_feed_offers_finding_files_by_it():
    plain = list(folder_read_schema()["properties"])
    assert "file_discovery" not in plain
    azure = list(AzureBlobSource.read_schema["properties"])
    # After the name filter, as the form showed it before the split.
    assert azure == [*plain[:2], "file_discovery", *plain[2:]]


def test_a_stores_read_settings_hold_only_what_its_schema_offers():
    source = _Store()
    source.read_options = {}
    assert source._settings("jsonl") == {"file_format": "jsonl", "json_columns": "fields"}
    azure = AzureBlobSource()
    azure.read_options = {}
    assert azure._settings("jsonl") == {"file_format": "jsonl", "file_discovery": "listing", "json_columns": "fields"}


def test_a_store_without_a_feed_always_lists():
    source = _Store()
    assert source._from_feed("data", "sales") is None
    assert source._feed_ready() is None
