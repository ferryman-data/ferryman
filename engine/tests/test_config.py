import socket
import pytest
from dataroute.config import Settings


def test_settings_db_url_from_env(monkeypatch):
    monkeypatch.setenv("DATAROUTE_DB_URL", "postgresql://user:pass@localhost/dataroute")
    s = Settings()
    assert s.db_url == "postgresql://user:pass@localhost/dataroute"


def test_settings_worker_id_defaults_to_hostname(monkeypatch):
    monkeypatch.delenv("DATAROUTE_WORKER_ID", raising=False)
    s = Settings()
    assert s.worker_id == socket.gethostname()


def test_settings_worker_id_from_env(monkeypatch):
    monkeypatch.setenv("DATAROUTE_WORKER_ID", "batch-worker-0")
    s = Settings()
    assert s.worker_id == "batch-worker-0"


def test_settings_scheduler_interval(monkeypatch):
    monkeypatch.setenv("DATAROUTE_DB_URL", "sqlite:///:memory:")
    monkeypatch.setenv("DATAROUTE_SCHEDULER_INTERVAL_SECONDS", "30")
    s = Settings()
    assert s.scheduler_interval_seconds == 30


def test_settings_stale_claim_threshold(monkeypatch):
    monkeypatch.setenv("DATAROUTE_DB_URL", "sqlite:///:memory:")
    s = Settings()
    assert s.stale_claim_threshold_seconds == 600
