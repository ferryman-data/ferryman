import pytest

from ferryman.connectors.delta_destination import DeltaDestination, _writing
from ferryman.connectors.registry import ConnectorRegistry


def test_the_base_is_never_a_connector_of_its_own():
    registry = ConnectorRegistry()
    registry.autodiscover()
    assert DeltaDestination.__abstractmethods__
    assert all(type(registry.get_destination(n)) is not DeltaDestination for n in registry.list_destinations())


def test_an_unreachable_table_names_its_store():
    with pytest.raises(ConnectionError, match="Could not reach the Delta table orders on A store: refused"):
        with _writing("orders", "A store"):
            raise OSError("refused")
