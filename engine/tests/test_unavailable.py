from types import SimpleNamespace

import pytest

from tests.conftest import started, unavailable


def _outcome(kind="DOCKER", reason="something is missing", **kwargs):
    try:
        unavailable(kind, reason, **kwargs)
    except pytest.skip.Exception as exc:
        return "skipped", str(exc)
    except pytest.fail.Exception as exc:
        return "failed", str(exc)
    return "returned", ""


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for kind in ("DOCKER", "MSSQL"):
        monkeypatch.delenv(f"FERRYMAN_REQUIRE_{kind}", raising=False)
        monkeypatch.delenv(f"FERRYMAN_ALLOW_SKIP_{kind}", raising=False)


def test_something_not_installed_skips_on_a_dev_machine():
    assert _outcome(reason="pyodbc is not installed")[0] == "skipped"


def test_something_not_installed_fails_where_it_is_required():
    # CI sets REQUIRE so a broken setup cannot pass green.
    import os

    os.environ["FERRYMAN_REQUIRE_DOCKER"] = "1"
    try:
        kind, message = _outcome(reason="testcontainers not installed")
    finally:
        del os.environ["FERRYMAN_REQUIRE_DOCKER"]
    assert kind == "failed"
    assert "FERRYMAN_REQUIRE_DOCKER" in message


def test_something_installed_but_not_answering_fails_loudly_by_default(monkeypatch):
    kind, message = _outcome(reason="Postgres container unavailable (is Docker running?): refused", broken=True)

    assert kind == "failed"
    assert "is Docker running" in message
    assert "FERRYMAN_ALLOW_SKIP_DOCKER" in message


def test_the_opt_out_turns_that_failure_back_into_a_skip(monkeypatch):
    monkeypatch.setenv("FERRYMAN_ALLOW_SKIP_DOCKER", "1")
    assert _outcome(reason="Docker is down", broken=True)[0] == "skipped"


def test_requiring_it_beats_the_opt_out(monkeypatch):
    monkeypatch.setenv("FERRYMAN_ALLOW_SKIP_DOCKER", "1")
    monkeypatch.setenv("FERRYMAN_REQUIRE_DOCKER", "1")
    assert _outcome(reason="Docker is down", broken=True)[0] == "failed"


def test_the_opt_out_is_per_kind(monkeypatch):
    monkeypatch.setenv("FERRYMAN_ALLOW_SKIP_DOCKER", "1")
    assert _outcome(kind="MSSQL", reason="SQL Server is down", broken=True)[0] == "failed"


class _Container:
    def __init__(self, failures, error):
        self.failures, self.error, self.starts = failures, error, 0

    def start(self):
        self.starts += 1
        if self.starts <= self.failures:
            raise self.error
        return self


def test_a_container_whose_image_pull_failed_is_started_again(mocker):
    from docker.errors import ImageNotFound

    sleep = mocker.patch("tests.conftest.time.sleep")
    container = _Container(2, ImageNotFound("No such image"))
    assert started(container) is container
    assert (container.starts, [c.args[0] for c in sleep.call_args_list]) == (3, [5, 20])


def test_a_pull_the_registry_refused_is_started_again(mocker):
    from docker.errors import APIError

    mocker.patch("tests.conftest.time.sleep")
    pull = SimpleNamespace(url="http+docker://localhost/v1.56/images/create?tag=1&fromImage=minio", status_code=500)
    container = _Container(1, APIError("429 Too Many Requests", response=pull))
    assert started(container) is container
    # The same answer to making the container is no pull, and is not sent again.
    create = SimpleNamespace(url="http+docker://localhost/v1.56/containers/create", status_code=500)
    container = _Container(1, APIError("port is already allocated", response=create))
    with pytest.raises(APIError):
        started(container)
    assert container.starts == 1


def test_an_image_that_never_pulls_fails_with_the_pull_error(mocker):
    from docker.errors import ImageNotFound

    mocker.patch("tests.conftest.time.sleep")
    container = _Container(9, ImageNotFound("No such image"))
    with pytest.raises(ImageNotFound):
        started(container)
    assert container.starts == 3


def test_a_container_that_fails_another_way_is_not_started_again(mocker):
    sleep = mocker.patch("tests.conftest.time.sleep")
    container = _Container(9, RuntimeError("Docker isn't running"))
    with pytest.raises(RuntimeError):
        started(container)
    assert (container.starts, sleep.call_count) == (1, 0)
