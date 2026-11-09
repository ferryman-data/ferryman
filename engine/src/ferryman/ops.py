import logging
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import sqlalchemy as sa
from prometheus_client import REGISTRY
from prometheus_client.exposition import choose_encoder
from sqlalchemy import Engine
from sqlalchemy.pool import NullPool

log = logging.getLogger(__name__)

Check = Callable[[], bool]

READY_TIMEOUT_SECONDS = 3


class Progress:
    # Liveness is "the process is still turning over", never "the database answers": a
    # liveness check that touched the database would restart every pod during a database
    # outage, which fixes nothing.
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._last = clock()

    def beat(self) -> None:
        self._last = self._clock()

    def fresh(self, max_age_seconds: float) -> bool:
        return self._clock() - self._last <= max_age_seconds


def database_reachable(engine: Engine) -> Check:
    # Its own unpooled engine with a connect timeout. Through the process's pool, a check
    # against an unreachable server waited on the OS (30s and more, past any probe timeout)
    # while holding a pool slot the process needed.
    connect_args = (
        {"connect_timeout": READY_TIMEOUT_SECONDS} if engine.dialect.name == "postgresql" else {}
    )
    probe = sa.create_engine(engine.url, poolclass=NullPool, connect_args=connect_args)

    def check() -> bool:
        try:
            with probe.connect() as conn:
                conn.execute(sa.text("SELECT 1"))
            return True
        except Exception:
            log.warning("Readiness: the control-plane database is unreachable", exc_info=True)
            return False

    return check


class OpsServer:
    # /metrics for every process, and the probes of the worker and scheduler, which serve no
    # other HTTP. Its own port and thread, which nothing routes to. The API answers its probes
    # on its own port, where they prove the server handling requests is serving, but never
    # its metrics: the web image forwards everything under /api to that port.
    def __init__(
        self, port: int, live: Check | None = None, ready: Check | None = None, host: str = "0.0.0.0"
    ) -> None:
        checks = {path: c for path, c in (("/livez", live), ("/readyz", ready)) if c is not None}
        self._server = ThreadingHTTPServer((host, port), _handler(checks))
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, name="ops-server", daemon=True)

    @property
    def port(self) -> int:
        return self._server.server_address[1]

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def _handler(checks: dict[str, Check]) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/metrics":
                encode, content_type = choose_encoder(self.headers.get("Accept", ""))
                self._reply(200, encode(REGISTRY), content_type)
                return
            check = checks.get(self.path)
            if check is None:
                self._reply(404, b"not found\n")
            elif check():
                self._reply(200, b"ok\n")
            else:
                self._reply(503, b"unavailable\n")

        def _reply(self, status: int, body: bytes, content_type: str = "text/plain; charset=utf-8") -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            # A probe every few seconds would bury the process's own log.
            pass

    return Handler
