import sys
from types import SimpleNamespace

import pytest

from ferryman.connectors.endpoints import Endpoint, UnresolvedHost, check_endpoint
from ferryman.errors import PipelineConfigError


@pytest.fixture(autouse=True)
def control_plane(monkeypatch):
    monkeypatch.setenv("FERRYMAN_DB_URL", "postgresql://u:p@127.0.0.1:5999/ferryman")


def test_link_local_addresses_are_refused():
    # Cloud metadata (169.254.169.254) and other link-local hosts are never a database.
    with pytest.raises(PipelineConfigError, match="link-local"):
        check_endpoint("169.254.169.254", 5432)


@pytest.mark.parametrize(
    "host", ["64:ff9b::a9fe:a9fe", "2002:a9fe:a9fe::1", "::169.254.169.254", "::ffff:169.254.169.254"]
)
def test_a_link_local_address_carried_inside_an_ipv6_one_is_refused(host):
    # NAT64, 6to4, IPv4-compatible and IPv4-mapped forms of 169.254.169.254 (#332).
    with pytest.raises(PipelineConfigError, match="link-local address 169.254.169.254"):
        check_endpoint(host, 5432)


@pytest.mark.parametrize(
    "host",
    [
        "fd00:ec2::254",
        "fd00:ec2::23",
        "fd20:ce::254",
        "168.63.129.16",
        "100.100.100.200",
        "192.0.0.192",
        "64:ff9b::a83f:8110",
    ],
)
def test_cloud_metadata_addresses_outside_the_link_local_range_are_refused(host):
    with pytest.raises(PipelineConfigError, match="cloud platform's own service address"):
        check_endpoint(host, 5432)


def test_an_ordinary_address_through_nat64_is_allowed_and_connected_to_as_given():
    # An IPv6-only network reaches IPv4 databases this way; the gateway's address is what to dial.
    assert check_endpoint("64:ff9b::a00:5", 5432).address == "64:ff9b::a00:5"
    assert check_endpoint("::1", 5432).address == "::1"


def test_the_control_plane_is_matched_through_an_address_that_carries_its_own():
    with pytest.raises(PipelineConfigError, match="control-plane"):
        check_endpoint("64:ff9b::7f00:1", 5999)


def test_the_control_plane_database_server_is_refused():
    # H-14: any member could point a connection at Ferryman's own database and stream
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
    monkeypatch.setenv("FERRYMAN_DB_URL", "postgresql://u:p@127.0.0.1/ferryman")
    with pytest.raises(PipelineConfigError, match="control-plane"):
        check_endpoint("127.0.0.1", 5432)


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "0"])
def test_the_unspecified_address_is_refused(host):
    # A connect to it reaches this machine: with the control plane on loopback, every spelling
    # of 127.0.0.1 was refused and 0.0.0.0 reached the same server (#325).
    with pytest.raises(PipelineConfigError, match="not a server's address"):
        check_endpoint(host, 5999)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://u@/ferryman?host=127.0.0.1&port=5999",
        "postgresql://u@/ferryman?host=127.0.0.1:5999",
        "postgresql+psycopg2://u@/ferryman?host=10.9.9.9,127.0.0.1&port=5999,5999",
        "postgresql+psycopg2://u@/ferryman?host=10.9.9.9:5999&host=127.0.0.1:5999",
    ],
)
def test_the_control_plane_is_found_when_its_url_names_the_host_in_the_query(monkeypatch, url):
    monkeypatch.setenv("FERRYMAN_DB_URL", url)
    with pytest.raises(PipelineConfigError, match="control-plane"):
        check_endpoint("127.0.0.1", 5999)
    check_endpoint("127.0.0.1", 5432)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://u@127.0.0.1/ferryman?port=5999",
        "postgresql://u@10.9.9.9:5432/ferryman?host=127.0.0.1&port=5999",
        "postgresql://u@10.9.9.9/ferryman?hostaddr=127.0.0.1&port=5999",
    ],
)
def test_a_host_or_port_in_the_query_replaces_the_urls_own_as_it_does_for_the_driver(monkeypatch, url):
    # SQLAlchemy hands the driver the query's host and port over the URL's (review of #338).
    monkeypatch.setenv("FERRYMAN_DB_URL", url)
    with pytest.raises(PipelineConfigError, match="control-plane"):
        check_endpoint("127.0.0.1", 5999)
    check_endpoint("127.0.0.1", 5432)


def test_an_empty_hostaddr_entry_leaves_that_hosts_name_in_use(monkeypatch):
    # libpq's rule (review of #338): only the entries given replace their hosts.
    monkeypatch.setenv(
        "FERRYMAN_DB_URL", "postgresql://u@/ferryman?host=127.0.0.3,db-b.invalid&hostaddr=,127.0.0.2&port=5999,5999"
    )
    for host in ("127.0.0.3", "127.0.0.2"):
        with pytest.raises(PipelineConfigError, match="control-plane"):
            check_endpoint(host, 5999)
    check_endpoint("127.0.0.1", 5999)


@pytest.mark.parametrize(
    "ports, guarded, free",
    [
        ("5999,", ("127.0.0.2", 5432), ("127.0.0.2", 5999)),
        (",5999", ("127.0.0.1", 5432), ("127.0.0.1", 5999)),
    ],
)
def test_an_empty_port_in_a_list_is_that_hosts_default(monkeypatch, ports, guarded, free):
    # libpq's rule; dropping the empty entry gave the host its neighbor's port.
    monkeypatch.setenv("FERRYMAN_DB_URL", f"postgresql://u@/ferryman?host=127.0.0.1,127.0.0.2&port={ports}")
    with pytest.raises(PipelineConfigError, match="control-plane"):
        check_endpoint(*guarded)
    check_endpoint(*free)


@pytest.mark.parametrize("url", ["postgresql://u@/ferryman?host=/var/run/postgresql", "postgresql://u@/ferryman"])
def test_a_control_plane_reached_by_socket_is_this_machine(monkeypatch, url):
    monkeypatch.setenv("FERRYMAN_DB_URL", url)
    with pytest.raises(PipelineConfigError, match="control-plane"):
        check_endpoint("localhost", 5432)
    check_endpoint("10.0.0.5", 5432)


def test_a_control_plane_host_that_does_not_resolve_refuses_instead_of_matching_nothing(monkeypatch):
    # While the name failed to resolve, the guard compared against no address at all, and a
    # connection given as the server's own IP address passed.
    monkeypatch.setenv("FERRYMAN_DB_URL", "postgresql://u:p@ferryman-db.invalid:5999/ferryman")
    with pytest.raises(UnresolvedHost, match="Ferryman's own database host"):
        check_endpoint("127.0.0.1", 5999)


def test_a_database_that_is_not_postgres_has_no_server_to_keep_off(monkeypatch):
    monkeypatch.setenv("FERRYMAN_DB_URL", "sqlite://")
    check_endpoint("127.0.0.1", 5432)


def test_a_destination_on_the_control_plane_is_refused_by_default():
    with pytest.raises(PipelineConfigError, match="control-plane"):
        check_endpoint("127.0.0.1", 5999, destination=True)


def test_the_deployment_can_allow_destinations_on_the_control_plane(monkeypatch):
    # Self-hosted users may want results next to Ferryman's own tables. Opt-in, per
    # deployment (environment), and for destinations only.
    monkeypatch.setenv("FERRYMAN_ALLOW_CONTROL_PLANE_DESTINATION", "true")
    assert check_endpoint("127.0.0.1", 5999, destination=True).control_plane is True
    assert check_endpoint("10.0.0.5", 5999, destination=True).control_plane is False


def test_allowing_destinations_never_opens_the_control_plane_to_sources(monkeypatch):
    # A source there would stream users and secrets out; the flag must not change that.
    monkeypatch.setenv("FERRYMAN_ALLOW_CONTROL_PLANE_DESTINATION", "true")
    with pytest.raises(PipelineConfigError, match="control-plane"):
        check_endpoint("127.0.0.1", 5999)


def test_link_local_stays_refused_for_destinations_when_allowed(monkeypatch):
    monkeypatch.setenv("FERRYMAN_ALLOW_CONTROL_PLANE_DESTINATION", "true")
    with pytest.raises(PipelineConfigError, match="link-local"):
        check_endpoint("169.254.169.254", 5432, destination=True)


def test_an_unresolvable_host_is_refused_and_can_be_retried():
    # Left to the driver, a name could fail this lookup and answer the driver's own with the
    # control plane. A ConnectionError, not a config error: DNS may answer next time.
    with pytest.raises(UnresolvedHost):
        check_endpoint("no-such-host.invalid", 5432)
    assert not issubclass(UnresolvedHost, PipelineConfigError)


def test_a_name_only_the_egress_proxy_knows_is_left_to_it(monkeypatch):
    monkeypatch.setenv("https_proxy", "http://proxy.internal:3128")
    assert check_endpoint("no-such-host.invalid", 443, https=True) == Endpoint("", control_plane=False)
    with pytest.raises(PipelineConfigError, match="link-local"):
        check_endpoint("169.254.169.254", 443, https=True)
    with pytest.raises(UnresolvedHost):
        check_endpoint("no-such-host.invalid", 5432)
    monkeypatch.setenv("no_proxy", "no-such-host.invalid")
    with pytest.raises(UnresolvedHost):
        check_endpoint("no-such-host.invalid", 443, https=True)


def _resolving(monkeypatch, answers):
    # A name server that answers each lookup of a name with the next address in its list.
    import ferryman.connectors.endpoints as endpoints

    real = endpoints.socket.getaddrinfo

    def getaddrinfo(host, port, *args, **kwargs):
        if host in answers:
            address = answers[host].pop(0)
            return [(2, 1, 6, "", (address, port))]
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(endpoints.socket, "getaddrinfo", getaddrinfo)


def test_the_checked_address_is_returned_to_connect_to():
    endpoint = check_endpoint("10.0.0.5", 5432)
    assert (endpoint.address, endpoint.control_plane) == ("10.0.0.5", False)


def test_postgres_connects_to_the_address_it_checked_not_the_name(monkeypatch):
    # DNS rebinding: a name answers the check with an allowed address and a second lookup with
    # Ferryman's own database. libpq gets hostaddr, so it never looks the name up again.
    import ferryman.connectors.destinations.postgres as dest_mod
    import ferryman.connectors.sources.postgres as src_mod

    for module, cls in ((src_mod, src_mod.PostgresSource), (dest_mod, dest_mod.PostgresDestination)):
        _resolving(monkeypatch, {"rebind.test": ["10.0.0.5", "127.0.0.1"]})
        seen = _capture(monkeypatch, module)
        with pytest.raises(RuntimeError):
            cls().connect({"host": "rebind.test", "port": 5999, "dbname": "d", "user": "u"})
        assert (seen["host"], seen["hostaddr"]) == ("rebind.test", "10.0.0.5")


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
    import ferryman.connectors.destinations.postgres as dest_mod
    import ferryman.connectors.sources.postgres as src_mod

    for module, cls in ((src_mod, src_mod.PostgresSource), (dest_mod, dest_mod.PostgresDestination)):
        seen = _capture(monkeypatch, module)
        with pytest.raises(PipelineConfigError):
            cls().connect({"host": "169.254.169.254", "dbname": "d", "user": "u"})
        assert seen == {}, "must refuse before opening a connection"


def test_postgres_connectors_set_a_connect_timeout(monkeypatch):
    # A blackholed host used to hang /test (and its API thread) indefinitely.
    import ferryman.connectors.destinations.postgres as dest_mod
    import ferryman.connectors.sources.postgres as src_mod

    for module, cls in ((src_mod, src_mod.PostgresSource), (dest_mod, dest_mod.PostgresDestination)):
        seen = _capture(monkeypatch, module)
        with pytest.raises(RuntimeError):
            cls().connect({"host": "10.255.255.1", "dbname": "d", "user": "u"})
        assert 0 < seen["connect_timeout"] <= 30


def test_azure_sql_checks_the_endpoint_and_sets_a_login_timeout(monkeypatch):
    from ferryman.connectors.sources.azure_sql import AzureSqlSource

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
