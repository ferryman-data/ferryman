import ipaddress
import socket

from sqlalchemy.engine import make_url

from dataroute.config import Settings
from dataroute.errors import PipelineConfigError

# Bounds the TCP connect + login of every connector. Without it a blackholed host held the
# API's /test request (and its worker thread) open indefinitely.
CONNECT_TIMEOUT_SECONDS = 10


def _addresses(host: str, port: int) -> set:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        return set()
    addresses = set()
    for info in infos:
        address = ipaddress.ip_address(info[4][0].split("%")[0])
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        addresses.add((address, int(port)))
    return addresses


def _control_plane(settings: Settings) -> set:
    url = make_url(settings.db_url)
    return _addresses(url.host, url.port or 5432) if url.host else set()


def check_endpoint(host: str, port: int, *, destination: bool = False) -> bool:
    # Connections are user-supplied, so the API and worker would otherwise connect wherever
    # a member points them. Private networks stay reachable — reaching internal databases is
    # the product's job — but not link-local (cloud metadata) and not DataRoute's own
    # database server, whose tables hold every tenant's secrets and users. Matched by
    # resolved address, so another spelling of the host doesn't get through. An unresolvable
    # host is left for the driver to report, but only a single name: libpq reads a comma
    # list (tried in turn) and a leading-slash Unix-socket directory differently from
    # getaddrinfo, so those would pass unresolved and still reach the control plane.
    if "," in host or host.startswith("/"):
        raise PipelineConfigError(
            f"{host!r} is not a single host name or address; host lists and socket paths "
            f"are not allowed"
        )
    resolved = _addresses(host, port)
    for address, _ in resolved:
        if address.is_link_local:
            raise PipelineConfigError(
                f"{host} resolves to the link-local address {address}; DataRoute does not "
                f"connect to link-local addresses"
            )
    settings = Settings()
    if not resolved & _control_plane(settings):
        return False
    # A deployment may opt in to writing results there (DATAROUTE_ALLOW_CONTROL_PLANE_
    # DESTINATION). Never for sources: reading is how secrets and users would leave. The
    # caller gets True and must keep the destination out of DataRoute's own schema.
    if destination and settings.allow_control_plane_destination:
        return True
    raise PipelineConfigError(
        f"{host}:{port} is DataRoute's own control-plane database server, which "
        f"connections may not use"
        + (
            " (a deployment can allow it for destinations with "
            "DATAROUTE_ALLOW_CONTROL_PLANE_DESTINATION=true)"
            if destination else ""
        )
    )
