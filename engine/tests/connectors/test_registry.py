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


def test_registering_another_connector_under_a_taken_name_raises():
    # L-13: the second silently replaced the first.
    class Impostor(FakeSource):
        pass

    registry = ConnectorRegistry()
    registry.register_source(FakeSource)
    with pytest.raises(ValueError, match="fake_source"):
        registry.register_source(Impostor)
    assert type(registry.get_source("fake_source")) is FakeSource


def test_registering_the_same_class_again_is_harmless():
    # autodiscover sees a class again in any module that imports it.
    registry = ConnectorRegistry()
    registry.register_source(FakeSource)
    registry.register_source(FakeSource)
    assert registry.list_sources() == ["fake_source"]


@pytest.fixture
def extra_source_modules(tmp_path, monkeypatch):
    import sys

    import dataroute.connectors.sources as sources_pkg

    def add(**modules):
        for name, code in modules.items():
            (tmp_path / f"{name}.py").write_text(code)
            monkeypatch.delitem(sys.modules, f"{sources_pkg.__name__}.{name}", raising=False)
        monkeypatch.setattr(sources_pkg, "__path__", [*sources_pkg.__path__, str(tmp_path)])
        added.extend(f"{sources_pkg.__name__}.{n}" for n in modules)

    added: list[str] = []
    yield add
    for name in added:
        sys.modules.pop(name, None)


def test_a_connector_module_that_fails_to_import_is_skipped(extra_source_modules, mocker):
    # L-13: one broken module (a missing optional driver imported at module level) took
    # down get_registry(), and with it the API catalog and every worker run.
    extra_source_modules(zz_broken="raise ImportError('no driver here')\n")
    # Not caplog: alembic's fileConfig in the migration tests disables existing loggers.
    log = mocker.patch("dataroute.connectors.registry.log")

    registry = ConnectorRegistry()
    registry.autodiscover()

    assert {"postgres", "azuresql"} <= set(registry.list_sources())
    assert "zz_broken" in log.exception.call_args.args


def test_autodiscovery_refuses_two_connectors_with_one_name(extra_source_modules):
    extra_source_modules(zz_clash=(
        "from dataroute.connectors.sources.postgres import PostgresSource\n"
        "class Clash(PostgresSource):\n"
        "    pass\n"
    ))

    with pytest.raises(ValueError, match="postgres"):
        ConnectorRegistry().autodiscover()


def test_a_failed_discovery_is_not_cached_as_a_half_populated_registry(extra_source_modules, monkeypatch):
    # get_registry() assigned the global before autodiscover() ran. When discovery raised
    # (two connectors with one name), the partial registry stayed cached: every later call
    # returned it without error, with connectors missing and the cause never raised again.
    import dataroute.connectors.registry as registry_module

    extra_source_modules(zz_clash=(
        "from dataroute.connectors.sources.postgres import PostgresSource\n"
        "class Clash(PostgresSource):\n"
        "    pass\n"
    ))
    monkeypatch.setattr(registry_module, "_registry", None)

    with pytest.raises(ValueError, match="postgres"):
        registry_module.get_registry()
    assert registry_module._registry is None
    with pytest.raises(ValueError, match="postgres"):
        registry_module.get_registry()
