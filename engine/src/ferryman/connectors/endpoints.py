import functools
import http.client
import ipaddress
import socket
import urllib.request
from dataclasses import dataclass
from typing import Any

from sqlalchemy.engine import make_url

from ferryman.config import Settings
from ferryman.errors import PipelineConfigError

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
    # driver's own lookup with Ferryman's database or the cloud metadata address.
    address: str
    control_plane: bool


# Metadata and platform services that sit outside the link-local range: AWS's over IPv6 and its EKS
# Pod Identity agent's, Google Cloud's over IPv6, Azure's WireServer, Alibaba Cloud's and Oracle
# Cloud's.
_METADATA = frozenset(
    ipaddress.ip_address(a)
    for a in (
        "fd00:ec2::254",
        "fd00:ec2::23",
        "fd20:ce::254",
        "168.63.129.16",
        "100.100.100.200",
        "192.0.0.192",
    )
)
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_IPV4_COMPATIBLE = ipaddress.ip_network("::/96")


def _reaches(address) -> list:
    # The address, and the IPv4 address an IPv6 one carries inside it (NAT64, 6to4, the old
    # IPv4-compatible form): a gateway delivers such a packet to the IPv4 host, so a rule
    # about that host has to see it. The address itself is still what is connected to.
    out = [address]
    if isinstance(address, ipaddress.IPv6Address):
        if address.sixtofour:
            out.append(address.sixtofour)
        elif address in _NAT64 or (address in _IPV4_COMPATIBLE and int(address) > 1):
            out.append(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF))
    return out


def _resolve(host: str, port: int) -> list:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        return []
    addresses = []
    for info in infos:
        address = ipaddress.ip_address(str(info[4][0]).split("%")[0])
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        if (address, int(port)) not in addresses:
            addresses.append((address, int(port)))
    return addresses


def _control_plane(settings: Settings) -> set:
    # Every (address, port) of Ferryman's own database server, read from its URL as the driver
    # reads it: the host may be in the query string, a list, or a socket directory (then the
    # server is this machine). A host that doesn't resolve raises, never answers "nothing":
    # compared against nothing, every connection passed for as long as the lookup failed.
    url = make_url(settings.db_url)
    if url.get_backend_name() != "postgresql":
        return set()
    found = set()
    for host, port in _database_hosts(url):
        resolved = _resolve(host, port)
        if not resolved:
            raise UnresolvedHost(f"could not resolve Ferryman's own database host {host!r}, to keep connections off it")
        found.update(resolved)
    return found


def _database_hosts(url) -> list[tuple[str, int]]:
    # Where the driver will connect, from the arguments SQLAlchemy's dialect hands it rather
    # than the URL's own host: a `host` or `port` in the query string replaces the URL's. Then
    # libpq's reading of them: a `hostaddr` entry is connected to in place of its `host` and an
    # empty one leaves the name in use, each is a comma list, one port serves every host, an
    # empty port is the default, and a host that is a socket directory, or no host at all,
    # means this machine.
    args = url.get_dialect()().create_connect_args(url)[1]
    hosts = str(args.get("host") or "").split(",")
    addresses = str(args.get("hostaddr") or "").split(",")
    # libpq refuses lists of different lengths; padded here, so that an address with no host
    # of its own is guarded all the same.
    hosts += [""] * (len(addresses) - len(hosts))
    hosts = [a.strip() or h for h, a in zip(hosts, addresses + [""] * len(hosts))]
    ports = [int(p) if p.strip() else 5432 for p in str(args.get("port") or "").split(",")]
    out: list[tuple[str, int]] = []
    for i, entry in enumerate(hosts):
        host = entry.strip()
        if not host or host.startswith("/"):
            host = "localhost"
        # libpq refuses a port list of another length than the host list; every port is taken
        # then, so that nothing it might have meant is left unguarded.
        mine = ports if len(ports) == 1 else [ports[i]] if len(ports) == len(hosts) else ports
        out.extend((host, port) for port in mine)
    return out


def check_endpoint(host: str, port: int, *, destination: bool = False, https: bool = False) -> Endpoint:
    # Connections are user-supplied, so the API and worker would otherwise connect wherever
    # a member points them. Private networks stay reachable — reaching internal databases is
    # the product's job — but not link-local (cloud metadata) and not Ferryman's own
    # database server, whose tables hold every tenant's secrets and users. Matched by
    # resolved address, so another spelling of the host doesn't get through, and the caller
    # connects to the address returned. Only a single name: libpq reads a comma list (tried in
    # turn) and a leading-slash Unix-socket directory differently from getaddrinfo.
    if "," in host or host.startswith("/"):
        raise PipelineConfigError(
            f"{host!r} is not a single host name or address; host lists and socket paths are not allowed"
        )
    resolved = _resolve(host, port)
    if not resolved and https and proxied(host):
        # Behind an egress proxy a name may be known to the proxy alone, which makes the
        # connection: there is no address here to check or to connect to.
        return Endpoint("", control_plane=False)
    if not resolved:
        # Left to the driver, a name could fail this lookup and answer the driver's.
        raise UnresolvedHost(f"could not resolve host name {host!r}")
    for address, _ in resolved:
        if address.is_unspecified:
            # 0.0.0.0 and :: name no server, and a connect to one reaches this machine: it
            # passed for the control plane's own address when that is loopback.
            raise PipelineConfigError(f"{host} resolves to {address}, which is not a server's address")
        for reached in _reaches(address):
            if reached.is_link_local:
                raise PipelineConfigError(
                    f"{host} resolves to the link-local address {reached}; Ferryman does not "
                    f"connect to link-local addresses"
                )
            if reached in _METADATA:
                raise PipelineConfigError(
                    f"{host} resolves to {reached}, a cloud platform's own service address; "
                    f"Ferryman does not connect to it"
                )
    settings = Settings()
    address = str(resolved[0][0])
    reached = {(inner, port) for outer, port in resolved for inner in _reaches(outer)}
    if not reached & _control_plane(settings):
        return Endpoint(address, control_plane=False)
    # A deployment may opt in to writing results there (FERRYMAN_ALLOW_CONTROL_PLANE_
    # DESTINATION). Never for sources: reading is how secrets and users would leave. The
    # caller gets control_plane=True and must keep the destination out of Ferryman's own schema.
    if destination and settings.allow_control_plane_destination:
        return Endpoint(address, control_plane=True)
    raise control_plane_refusal(f"{host}:{port}", destination)


def control_plane_refusal(where: str, destination: bool) -> PipelineConfigError:
    return PipelineConfigError(
        f"{where} is Ferryman's own control-plane database server, which connections may not use"
        + (
            " (a deployment can allow it for destinations with FERRYMAN_ALLOW_CONTROL_PLANE_DESTINATION=true)"
            if destination
            else ""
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


def pinned_opener(host: str, endpoint: Endpoint) -> urllib.request.OpenerDirector:
    # For one HTTPS request to a host that was checked: no redirect is followed, and the
    # connection is made to the address checked, unless a proxy makes it for us.
    handlers: list[Any] = [NoRedirects] if proxied(host) else [NoRedirects, PinnedHTTPS(endpoint.address)]
    return urllib.request.build_opener(*handlers)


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
