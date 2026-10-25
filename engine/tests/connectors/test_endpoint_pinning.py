import socket

import psycopg2
import pytest

from dataroute.connectors.destinations.postgres import PostgresDestination
from dataroute.connectors.sources.postgres import PostgresSource

NAME = "rebind.invalid"


def test_libpq_connects_to_the_checked_address_and_never_looks_the_name_up(pg_config, monkeypatch):
    # Only the guard's lookup (Python's getaddrinfo, patched here) knows the name; libpq does its
    # own lookups in C and can't. So a connection that succeeds went to the address the guard
    # checked, and a rebinding name gets no second answer.
    real = socket.getaddrinfo
    address = real(pg_config["host"], pg_config["port"], type=socket.SOCK_STREAM)[0][4][0]

    def getaddrinfo(host, port, *args, **kwargs):
        if host == NAME:
            return [(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    with pytest.raises(psycopg2.OperationalError):
        psycopg2.connect(**{**pg_config, "host": NAME, "connect_timeout": 5})

    for connector in (PostgresSource(), PostgresDestination()):
        connector.connect({**pg_config, "host": NAME, "schema": "public"})
        with connector._conn.cursor() as cur:
            cur.execute("SELECT 1")
            assert cur.fetchone() == (1,)
        connector.close()
