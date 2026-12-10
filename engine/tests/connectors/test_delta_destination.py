import pyarrow as pa
import pytest

from ferryman.connectors.delta_destination import DeltaDestination, _value, _writing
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


def test_bytes_inside_a_list_are_written_as_their_hex():
    # psycopg2 hands a bytea[] over as a list of memoryviews, which went into the JSON as their
    # addresses in memory ("<memory at 0x7f…>"): no bytes kept, and another text on every run.
    blobs = [memoryview(b"\x00\xff"), None, b""]
    assert _value(blobs, pa.string()) == '["0x00ff", null, "0x"]'
    assert _value(blobs, pa.large_string()) == '["0x00ff", null, "0x"]'
