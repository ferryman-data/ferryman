from typing import Iterator

import pytest

from dataroute.connectors.registry import ConnectorRegistry
from dataroute.connectors.base import BaseSource, BaseDestination, SourceSchema, WriteResult
from dataroute.enums import ReadStrategy, WriteMode, DeleteStrategy
from dataroute.records import Record


class FakeSource(BaseSource):
    name = "fake_source"
    version = "1.0.0"
    supported_strategies = [ReadStrategy.FULL_LOAD]
    config_schema = {}

    def connect(self, config): pass
    def discover(self): return SourceSchema("t", {})
    def extract(self, stream, state): return iter([])
    def close(self): pass


class FakeDestination(BaseDestination):
    name = "fake_dest"
    version = "1.0.0"
    supported_write_modes = [WriteMode.MERGE]
    config_schema = {}

    def connect(self, config): pass
    def prepare_staging_table(self, pid, stream, schema, pk): pass
    def write_staging(self, table, records): pass
    def merge_to_final(self, table, stream, pks, wm, ds): return WriteResult(0, 0, 0)
    def apply_changes(self, table, stream, pks, ds): return WriteResult(0, 0, 0)
    def cleanup_stale_staging_tables(self, ids): return 0
    def close(self): pass


def test_registry_register_and_get_source():
    registry = ConnectorRegistry()
    registry.register_source(FakeSource)
    src = registry.get_source("fake_source")
    assert isinstance(src, FakeSource)


def test_registry_register_and_get_destination():
    registry = ConnectorRegistry()
    registry.register_destination(FakeDestination)
    dest = registry.get_destination("fake_dest")
    assert isinstance(dest, FakeDestination)


def test_registry_unknown_source_raises():
    registry = ConnectorRegistry()
    with pytest.raises(KeyError, match="unknown_src"):
        registry.get_source("unknown_src")


def test_registry_unknown_destination_raises():
    registry = ConnectorRegistry()
    with pytest.raises(KeyError, match="unknown_dest"):
        registry.get_destination("unknown_dest")


def test_registry_list_sources():
    registry = ConnectorRegistry()
    registry.register_source(FakeSource)
    assert "fake_source" in registry.list_sources()


def test_registry_list_destinations():
    registry = ConnectorRegistry()
    registry.register_destination(FakeDestination)
    assert "fake_dest" in registry.list_destinations()
