import functools
import http.client
import ipaddress
import socket
import urllib.request
from dataclasses import dataclass

from sqlalchemy.engine import make_url

from dataroute.config import Settings
from dataroute.errors import PipelineConfigError

# Bounds the TCP connect + login of every connector. Without it a blackholed host held the
# API's /test request (and its worker thread) open indefinitely.
CONNECT_TIMEOUT_SECONDS = 10


class UnresolvedHost(ConnectionError):
    # Not a PipelineConfigError: a name that doesn't resolve now may next time (a DNS blip), so
    # the run is retried rather than ended for good.
    pass


@dataclass(frozen=True)
class Endpoint:
    # The address the check passed, in getaddrinfo's order. Connect to it, never to the name
    # again: a name that resolved to an allowed address for the check could answer the
    # driver's own lookup with DataRoute's database or the cloud metadata address.
    address: str
    control_plane: bool


def _resolve(host: str, port: int) -> list:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        return []
    addresses = []
    for info in infos:
        address = ipaddress.ip_address(info[4][0].split("%")[0])
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        if (address, int(port)) not in addresses:
            addresses.append((address, int(port)))
    return addresses


def _control_plane(settings: Settings) -> set:
    url = make_url(settings.db_url)
    return set(_resolve(url.host, url.port or 5432)) if url.host else set()


def check_endpoint(host: str, port: int, *, destination: bool = False) -> Endpoint:
    # Connections are user-supplied, so the API and worker would otherwise connect wherever
    # a member points them. Private networks stay reachable — reaching internal databases is
    # the product's job — but not link-local (cloud metadata) and not DataRoute's own
    # database server, whose tables hold every tenant's secrets and users. Matched by
    # resolved address, so another spelling of the host doesn't get through, and the caller
    # connects to the address returned. Only a single name: libpq reads a comma list (tried in
    # turn) and a leading-slash Unix-socket directory differently from getaddrinfo.
    if "," in host or host.startswith("/"):
        raise PipelineConfigError(
            f"{host!r} is not a single host name or address; host lists and socket paths "
            f"are not allowed"
        )
    resolved = _resolve(host, port)
    if not resolved:
        # Left to the driver, a name could fail this lookup and answer the driver's.
        raise UnresolvedHost(f"could not resolve host name {host!r}")
    for address, _ in resolved:
        if address.is_link_local:
            raise PipelineConfigError(
                f"{host} resolves to the link-local address {address}; DataRoute does not "
                f"connect to link-local addresses"
            )
    settings = Settings()
    address = str(resolved[0][0])
    if not set(resolved) & _control_plane(settings):
        return Endpoint(address, control_plane=False)
    # A deployment may opt in to writing results there (DATAROUTE_ALLOW_CONTROL_PLANE_
    # DESTINATION). Never for sources: reading is how secrets and users would leave. The
    # caller gets control_plane=True and must keep the destination out of DataRoute's own schema.
    if destination and settings.allow_control_plane_destination:
        return Endpoint(address, control_plane=True)
    raise PipelineConfigError(
        f"{host}:{port} is DataRoute's own control-plane database server, which "
        f"connections may not use"
        + (
            " (a deployment can allow it for destinations with "
            "DATAROUTE_ALLOW_CONTROL_PLANE_DESTINATION=true)"
            if destination else ""
        )
    )


class NoRedirects(urllib.request.HTTPRedirectHandler):
    # A redirect would send the request somewhere check_endpoint never saw.
    def redirect_request(self, *args, **kwargs):
        return None


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    # Connects to the address the check passed instead of resolving the name again; the name
    # still goes into SNI and the certificate check, and the URL still sets the Host header.
    def __init__(self, host, *, address: str, **kwargs):
        super().__init__(host, **kwargs)
        self._address = address

    def connect(self):
        sock = socket.create_connection((self._address, self.port), self.timeout, self.source_address)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class PinnedHTTPS(urllib.request.HTTPSHandler):
    def __init__(self, address: str):
        super().__init__()
        self._address = address

    def https_open(self, req):
        connection = functools.partial(PinnedHTTPSConnection, address=self._address)
        return self.do_open(connection, req, context=self._context)


def pinned_pool(host: str, address: str, *, port: int = 443, **pool_kw):
    # PinnedHTTPS for many requests to one host: urllib3 keeps the connection open between them.
    # The same pin: the name goes into SNI and the certificate check, the caller sends it as
    # Host, and the connection goes to the checked address. urllib3 is imported here, by the
    # connectors that use it.
    import urllib3

    return urllib3.HTTPSConnectionPool(address, port, server_hostname=host, assert_hostname=host, **pool_kw)


def proxied(host: str) -> bool:
    # Through an egress proxy the proxy resolves the name, so there is no address to pin.
    return bool(urllib.request.getproxies().get("https")) and not urllib.request.proxy_bypass(host)
