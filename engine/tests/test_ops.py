import time
import urllib.error
import urllib.request

import pytest
import sqlalchemy as sa

from dataroute.ops import READY_TIMEOUT_SECONDS, OpsServer, Progress, database_reachable


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_progress_is_fresh_until_it_goes_quiet_for_longer_than_the_limit():
    clock = _Clock()
    progress = Progress(clock=clock)
    clock.now += 600
    assert progress.fresh(600)
    clock.now += 1
    assert not progress.fresh(600)


def test_a_beat_makes_progress_fresh_again():
    clock = _Clock()
    progress = Progress(clock=clock)
    clock.now += 700
    progress.beat()
    assert progress.fresh(600)


def test_database_reachable_answers_true_while_the_database_answers():
    engine = sa.create_engine("sqlite://")
    assert database_reachable(engine)() is True


def test_database_reachable_answers_false_instead_of_raising(mocker):
    mocker.patch("dataroute.ops.log")
    # Nothing listens on port 1, so the connection is refused at once.
    engine = sa.create_engine("postgresql://dataroute@127.0.0.1:1/dataroute")
    assert database_reachable(engine)() is False


def test_database_reachable_gives_up_within_its_timeout_on_a_silent_host(mocker):
    # 192.0.2.1 is TEST-NET-1, never routed: a connection attempt gets no answer at all,
    # which is what an unreachable database looks like from inside a cluster.
    mocker.patch("dataroute.ops.log")
    engine = sa.create_engine("postgresql://dataroute@192.0.2.1:5432/dataroute")
    started = time.monotonic()
    assert database_reachable(engine)() is False
    assert time.monotonic() - started < READY_TIMEOUT_SECONDS + 2


def _get(server: OpsServer, path: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{server.port}{path}", timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


@pytest.fixture
def serve():
    servers = []

    def start(live=None, ready=None):
        server = OpsServer(0, live=live, ready=ready, host="127.0.0.1")
        server.start()
        servers.append(server)
        return server

    yield start
    for server in servers:
        server.stop()


def test_probes_answer_200_when_their_check_passes(serve):
    server = serve(live=lambda: True, ready=lambda: True)
    assert _get(server, "/livez") == (200, "ok\n")
    assert _get(server, "/readyz") == (200, "ok\n")


def test_each_probe_answers_from_its_own_check(serve):
    server = serve(live=lambda: True, ready=lambda: False)
    assert _get(server, "/livez")[0] == 200
    assert _get(server, "/readyz") == (503, "unavailable\n")


def test_a_failing_liveness_check_is_503(serve):
    server = serve(live=lambda: False, ready=lambda: True)
    assert _get(server, "/livez")[0] == 503


def test_any_other_path_is_404(serve):
    server = serve(live=lambda: True, ready=lambda: True)
    assert _get(server, "/")[0] == 404
    assert _get(server, "/livez/")[0] == 404


def test_metrics_serves_the_process_registry(serve):
    from prometheus_client import Counter

    Counter("dataroute_test_ops_served", "Proves /metrics reads the process registry.").inc()
    status, body = _get(serve(), "/metrics")
    assert status == 200
    assert "dataroute_test_ops_served_total 1.0" in body
    assert "python_info" in body


def test_metrics_speaks_openmetrics_to_a_scraper_that_asks_for_it(serve):
    request = urllib.request.Request(f"http://127.0.0.1:{serve().port}/metrics")
    request.add_header("Accept", "application/openmetrics-text; version=1.0.0")
    with urllib.request.urlopen(request, timeout=5) as r:
        assert r.headers["Content-Type"].startswith("application/openmetrics-text")
        assert r.read().decode().rstrip().endswith("# EOF")


def test_a_server_without_probes_answers_only_metrics(serve):
    # The API's: its probes are on its own port.
    server = serve()
    assert _get(server, "/livez")[0] == 404
    assert _get(server, "/readyz")[0] == 404
    assert _get(server, "/metrics")[0] == 200
