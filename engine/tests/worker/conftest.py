from unittest.mock import MagicMock

from ferryman.connectors.base import SchemaChanges, WriteResult
from ferryman.enums import DeleteStrategy, WriteMode


def fake_destination(changes: SchemaChanges | None = None, written: WriteResult | None = None) -> MagicMock:
    # A destination the executor can run against: every write mode and delete strategy, no
    # namespace, and a staging table that changed nothing unless `changes` says otherwise.
    dst = MagicMock()
    dst.supported_write_modes = [WriteMode.APPEND, WriteMode.MERGE, WriteMode.REPLACE]
    dst.supported_delete_strategies = [DeleteStrategy.IGNORE, DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE]
    dst.namespace_key = None
    dst.namespace_creatable = False
    dst.target_schema = {}
    dst.max_name_bytes = None
    dst.max_name_chars = None
    dst.target_options = {}
    dst.default_table.side_effect = lambda stream, options: stream
    dst.column_name.side_effect = lambda name: name
    dst.name_problems.return_value = []
    dst.prepare_staging_table.return_value = changes or SchemaChanges()
    dst.lossy_columns.return_value = []
    dst.merge_to_final.return_value = written or WriteResult(records_written=0, records_skipped=0)
    return dst


def fake_registry(source, destination=None) -> MagicMock:
    # A registry holding one source and one destination the test prepared, handed out as
    # ConnectorRegistry makes them: with the settings the executor gives set on them.
    def made(connector):
        def make(name, **settings):
            for setting, value in settings.items():
                setattr(connector, setting, value)
            return connector

        return make

    destination = destination or fake_destination()
    registry = MagicMock()
    registry.source_type.return_value = source
    registry.get_source.side_effect = made(source)
    registry.destination_type.return_value = destination
    registry.get_destination.side_effect = made(destination)
    return registry
