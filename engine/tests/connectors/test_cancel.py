import threading
import time

import psycopg2
import pytest

from dataroute.connectors.destinations.postgres import PostgresDestination
from dataroute.connectors.sources.postgres import PostgresSource


def _cancel_while_blocked(connector):
    # The run's thread blocked in a query; the heartbeat thread cancels it past the time limit.
    errors = []

    def blocked():
        try:
            with connector._conn.cursor() as cur:
                cur.execute("SELECT pg_sleep(30)")
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=blocked)
    started = time.monotonic()
    thread.start()
    time.sleep(0.5)
    connector.cancel()
    thread.join(10)
    return errors, time.monotonic() - started


@pytest.mark.parametrize("connector_cls", [PostgresSource, PostgresDestination])
def test_cancel_from_another_thread_interrupts_a_running_query(pg_config, connector_cls):
    connector = connector_cls()
    connector.connect(pg_config)
    try:
        errors, elapsed = _cancel_while_blocked(connector)
        assert len(errors) == 1
        assert isinstance(errors[0], psycopg2.extensions.QueryCanceledError)
        assert elapsed < 5
    finally:
        connector.close()


@pytest.mark.parametrize("connector_cls", [PostgresSource, PostgresDestination])
def test_cancel_with_nothing_running_leaves_the_connection_usable(pg_config, connector_cls):
    connector = connector_cls()
    connector.connect(pg_config)
    try:
        connector.cancel()
        with connector._conn.cursor() as cur:
            cur.execute("SELECT 1")
            assert cur.fetchone() == (1,)
    finally:
        connector.close()


@pytest.mark.parametrize("connector_cls", [PostgresSource, PostgresDestination])
def test_cancel_before_connecting_does_nothing(connector_cls):
    connector_cls().cancel()
