import sys
from types import SimpleNamespace

import pytest

from dataroute.connectors.endpoints import check_endpoint
from dataroute.errors import PipelineConfigError


@pytest.fixture(autouse=True)
def control_plane(monkeypatch):
    monkeypatch.setenv("DATAROUTE_DB_URL", "postgresql://u:p@127.0.0.1:5999/dataroute")


def test_link_local_addresses_are_refused():
    # Cloud metadata (169.254.169.254) and other link-local hosts are never a database.
    with pytest.raises(PipelineConfigError, match="link-local"):
        check_endpoint("169.254.169.254", 5432)


def test_the_control_plane_database_server_is_refused():
    # H-14: any member could point a connection at DataRoute's own database and stream
    # `secrets` / `users` out of it.
    with pytest.raises(PipelineConfigError, match="control-plane"):
        check_endpoint("127.0.0.1", 5999)


def test_the_control_plane_is_matched_by_address_not_spelling():
    with pytest.raises(PipelineConfigError, match="control-plane"):
        check_endpoint("localhost", 5999)


def test_other_ports_and_hosts_are_allowed():
    check_endpoint("127.0.0.1", 5432)
    check_endpoint("10.0.0.5", 5999)


def test_control_plane_url_without_a_port_means_5432(monkeypatch):
    monkeypatch.setenv("DATAROUTE_DB_URL", "postgresql://u:p@127.0.0.1/dataroute")
    with pytest.raises(PipelineConfigError, match="control-plane"):
        check_endpoint("127.0.0.1", 5432)


def test_a_destination_on_the_control_plane_is_refused_by_default():
    with pytest.raises(PipelineConfigError, match="control-plane"):
        check_endpoint("127.0.0.1", 5999, destination=True)


def test_the_deployment_can_allow_destinations_on_the_control_plane(monkeypatch):
    # Self-hosted users may want results next to DataRoute's own tables. Opt-in, per
    # deployment (environment), and for destinations only.
    monkeypatch.setenv("DATAROUTE_ALLOW_CONTROL_PLANE_DESTINATION", "true")
    assert check_endpoint("127.0.0.1", 5999, destination=True) is True
    assert check_endpoint("10.0.0.5", 5999, destination=True) is False


def test_allowing_destinations_never_opens_the_control_plane_to_sources(monkeypatch):
    # A source there would stream users and secrets out; the flag must not change that.
    monkeypatch.setenv("DATAROUTE_ALLOW_CONTROL_PLANE_DESTINATION", "true")
    with pytest.raises(PipelineConfigError, match="control-plane"):
        check_endpoint("127.0.0.1", 5999)


def test_link_local_stays_refused_for_destinations_when_allowed(monkeypatch):
    monkeypatch.setenv("DATAROUTE_ALLOW_CONTROL_PLANE_DESTINATION", "true")
    with pytest.raises(PipelineConfigError, match="link-local"):
        check_endpoint("169.254.169.254", 5432, destination=True)


def test_an_unresolvable_host_is_left_to_the_driver():
    check_endpoint("no-such-host.invalid", 5432)


@pytest.mark.parametrize("host", ["decoy.invalid,127.0.0.1", "127.0.0.1,decoy.invalid", "a, b"])
def test_a_multi_host_list_is_refused(host):
    # libpq accepts `host=a,b` and tries each in turn; getaddrinfo can't resolve the whole
    # string, so the guard saw no addresses and let a list ending in the control plane through.
    with pytest.raises(PipelineConfigError, match="single host"):
        check_endpoint(host, 5999)


@pytest.mark.parametrize("host", ["/var/run/postgresql", "/tmp"])
def test_a_unix_socket_directory_is_refused(host):
    with pytest.raises(PipelineConfigError, match="single host"):
        check_endpoint(host, 5432)


def test_an_ipv4_mapped_address_is_checked_as_its_ipv4_address():
    with pytest.raises(PipelineConfigError, match="link-local"):
        check_endpoint("::ffff:169.254.169.254", 5432)
    with pytest.raises(PipelineConfigError, match="control-plane"):
        check_endpoint("::ffff:127.0.0.1", 5999)


def _capture(monkeypatch, module):
    seen = {}

    def fake_connect(*args, **kwargs):
        seen.update(kwargs)
        raise RuntimeError("stop before any I/O")

    monkeypatch.setattr(module.psycopg2, "connect", fake_connect)
    return seen


def test_postgres_connectors_check_the_endpoint_before_connecting(monkeypatch):
    import dataroute.connectors.destinations.postgres as dest_mod
    import dataroute.connectors.sources.postgres as src_mod

    for module, cls in ((src_mod, src_mod.PostgresSource), (dest_mod, dest_mod.PostgresDestination)):
        seen = _capture(monkeypatch, module)
        with pytest.raises(PipelineConfigError):
            cls().connect({"host": "169.254.169.254", "dbname": "d", "user": "u"})
        assert seen == {}, "must refuse before opening a connection"


def test_postgres_connectors_set_a_connect_timeout(monkeypatch):
    # A blackholed host used to hang /test (and its API thread) indefinitely.
    import dataroute.connectors.destinations.postgres as dest_mod
    import dataroute.connectors.sources.postgres as src_mod

    for module, cls in ((src_mod, src_mod.PostgresSource), (dest_mod, dest_mod.PostgresDestination)):
        seen = _capture(monkeypatch, module)
        with pytest.raises(RuntimeError):
            cls().connect({"host": "10.255.255.1", "dbname": "d", "user": "u"})
        assert 0 < seen["connect_timeout"] <= 30


def test_azure_sql_checks_the_endpoint_and_sets_a_login_timeout(monkeypatch):
    from dataroute.connectors.sources.azure_sql import AzureSqlSource

    seen = {}

    def fake_connect(conn_str, **kwargs):
        seen.update(kwargs)
        raise RuntimeError("stop")

    monkeypatch.setitem(sys.modules, "pyodbc", SimpleNamespace(connect=fake_connect))
    with pytest.raises(PipelineConfigError):
        AzureSqlSource().connect({"server": "169.254.169.254", "database": "d", "user": "u"})
    assert seen == {}
    with pytest.raises(RuntimeError):
        AzureSqlSource().connect({"server": "10.255.255.1", "database": "d", "user": "u"})
    assert 0 < seen["timeout"] <= 30
