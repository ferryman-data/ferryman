import base64
import socket
import traceback
from pathlib import Path

import pytest
import yaml
from cryptography.fernet import Fernet
from pydantic import ValidationError

from ferryman.config import PUBLISHED_SECRET_KEYS, PUBLISHED_SESSION_SECRETS, Settings


def test_settings_db_url_from_env(monkeypatch):
    monkeypatch.setenv("FERRYMAN_DB_URL", "postgresql://user:pass@localhost/ferryman")
    s = Settings()
    assert s.db_url == "postgresql://user:pass@localhost/ferryman"


def test_settings_worker_id_defaults_to_hostname(monkeypatch):
    monkeypatch.delenv("FERRYMAN_WORKER_ID", raising=False)
    s = Settings()
    assert s.worker_id == socket.gethostname()


def test_the_default_worker_id_is_read_when_settings_are_created_not_when_the_module_loads(monkeypatch):
    # A class-body default ran once at import, so a host renamed after the process started (a
    # laptop given a "-2" name on a network clash) kept its old name as the worker id.
    monkeypatch.delenv("FERRYMAN_WORKER_ID", raising=False)
    monkeypatch.setattr(socket, "gethostname", lambda: "renamed-host")

    assert Settings().worker_id == "renamed-host"


def test_settings_worker_id_from_env(monkeypatch):
    monkeypatch.setenv("FERRYMAN_WORKER_ID", "batch-worker-0")
    s = Settings()
    assert s.worker_id == "batch-worker-0"


def test_settings_scheduler_interval(monkeypatch):
    monkeypatch.setenv("FERRYMAN_DB_URL", "sqlite:///:memory:")
    monkeypatch.setenv("FERRYMAN_SCHEDULER_INTERVAL_SECONDS", "30")
    s = Settings()
    assert s.scheduler_interval_seconds == 30


def test_settings_stale_claim_threshold(monkeypatch):
    monkeypatch.setenv("FERRYMAN_DB_URL", "sqlite:///:memory:")
    s = Settings()
    assert s.stale_claim_threshold_seconds == 600


def test_settings_worker_heartbeat_default_is_well_inside_the_stale_threshold(monkeypatch):
    monkeypatch.delenv("FERRYMAN_WORKER_HEARTBEAT_SECONDS", raising=False)
    monkeypatch.delenv("FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS", raising=False)
    s = Settings()
    assert s.worker_heartbeat_seconds * 3 <= s.stale_claim_threshold_seconds


def test_settings_reject_a_heartbeat_slower_than_the_stale_threshold(monkeypatch):
    # The sweeper would re-queue every live run between beats.
    monkeypatch.setenv("FERRYMAN_WORKER_HEARTBEAT_SECONDS", "600")
    monkeypatch.setenv("FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS", "600")
    with pytest.raises(ValueError, match="heartbeat"):
        Settings()


def test_settings_reject_a_heartbeat_over_half_the_stale_threshold(monkeypatch):
    # One second under the threshold was allowed, so a single late beat re-queued a live run (#253).
    monkeypatch.setenv("FERRYMAN_WORKER_HEARTBEAT_SECONDS", "30")
    monkeypatch.setenv("FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS", "59")
    with pytest.raises(ValueError, match="at most half"):
        Settings()
    monkeypatch.setenv("FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS", "60")
    assert Settings().stale_claim_threshold_seconds == 60


@pytest.mark.parametrize(
    "name",
    [
        "BATCH_SIZE",
        "WORKER_POLL_INTERVAL_SECONDS",
        "SCHEDULER_INTERVAL_SECONDS",
        "STALE_CLAIM_THRESHOLD_SECONDS",
        "WORKER_HEARTBEAT_SECONDS",
    ],
)
@pytest.mark.parametrize("value", ["0", "-1"])
def test_settings_reject_an_interval_or_batch_that_is_not_positive(monkeypatch, name, value):
    # A negative scheduler interval ended the scheduler after each tick; a poll interval of 0
    # had an idle worker query without pause.
    monkeypatch.setenv(f"FERRYMAN_{name}", value)
    with pytest.raises(ValueError, match=name.lower()):
        Settings()


def test_the_ops_port_defaults_to_9110(monkeypatch):
    monkeypatch.delenv("FERRYMAN_OPS_PORT", raising=False)
    assert Settings().ops_port == 9110


@pytest.mark.parametrize("port", ["0", "65536"])
def test_settings_reject_an_ops_port_outside_the_tcp_range(monkeypatch, port):
    monkeypatch.setenv("FERRYMAN_OPS_PORT", port)
    with pytest.raises(ValueError, match="ops_port"):
        Settings()


def test_a_run_may_take_24_hours_by_default(monkeypatch):
    monkeypatch.delenv("FERRYMAN_RUN_TIMEOUT_SECONDS", raising=False)
    assert Settings().run_timeout_seconds == 86_400


def test_settings_reject_a_run_time_limit_of_zero(monkeypatch):
    monkeypatch.setenv("FERRYMAN_RUN_TIMEOUT_SECONDS", "0")
    with pytest.raises(ValueError, match="run_timeout_seconds"):
        Settings()


def test_run_history_is_kept_90_days_and_the_audit_log_for_good_by_default(monkeypatch):
    monkeypatch.delenv("FERRYMAN_RUN_RETENTION_DAYS", raising=False)
    monkeypatch.delenv("FERRYMAN_AUDIT_RETENTION_DAYS", raising=False)
    s = Settings()
    assert (s.run_retention_days, s.audit_retention_days) == (90, 0)


def test_settings_reject_a_negative_retention(monkeypatch):
    monkeypatch.setenv("FERRYMAN_AUDIT_RETENTION_DAYS", "-1")
    with pytest.raises(ValueError, match="audit_retention_days"):
        Settings()


def test_a_key_gets_600_requests_a_minute_by_default(monkeypatch):
    monkeypatch.delenv("FERRYMAN_API_KEY_RATE_LIMIT", raising=False)
    assert Settings().api_key_rate_limit == 600


@pytest.mark.parametrize("value", ["-1", "10001"])
def test_the_key_rate_limit_is_0_to_10000(monkeypatch, value):
    # The limiter keeps a timestamp per request in the window, per key, so a huge limit is memory.
    monkeypatch.setenv("FERRYMAN_API_KEY_RATE_LIMIT", value)
    with pytest.raises(ValueError, match="api_key_rate_limit"):
        Settings()


SECRETS = {
    "FERRYMAN_SECRET_KEY": "SECRET-KEY-VALUE",
    "FERRYMAN_API_SESSION_SECRET": "SESSION-SECRET-VALUE",
    "FERRYMAN_DB_URL": "postgresql://u:DB-PASSWORD@db/ferryman",
}


@pytest.mark.parametrize(
    "bad",
    [
        {"FERRYMAN_WORKER_HEARTBEAT_SECONDS": "9999"},  # a model validator, which saw every input
        {"FERRYMAN_OPS_PORT": "0"},
        {"FERRYMAN_OPS_PORT": "not-a-port"},
    ],
)
def test_a_settings_error_names_the_problem_without_echoing_any_value(monkeypatch, bad):
    # The error becomes the crash log entry (logs.configure_logging's excepthook); pydantic put
    # every input value in it, so one bad setting logged the Fernet key and the session secret.
    for name, value in {**SECRETS, **bad}.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError) as exc:
        Settings()
    # What the crash log carries: the formatted traceback (exc.errors() still holds the input,
    # but nothing logs it).
    text = "".join(traceback.format_exception(exc.value))
    assert not [value for value in SECRETS.values() if value in text]
    assert "input_value" not in text


def test_only_localhost_is_a_trusted_proxy_by_default(monkeypatch):
    monkeypatch.delenv("FERRYMAN_TRUSTED_PROXIES", raising=False)
    assert Settings().trusted_proxies == ["127.0.0.1/32"]


def test_trusted_proxies_are_a_comma_separated_list_of_addresses_and_ranges(monkeypatch):
    monkeypatch.setenv("FERRYMAN_TRUSTED_PROXIES", " 10.211.88.10, 172.16.0.0/12 ,,fd00::1")
    assert Settings().trusted_proxies == ["10.211.88.10/32", "172.16.0.0/12", "fd00::1/128"]


@pytest.mark.parametrize("value", ["*", "web", "10.0.0.0/33"])
def test_a_trusted_proxy_must_be_an_address_or_range(monkeypatch, value):
    # "*" would believe any client's X-Forwarded-For; whoever means every address writes 0.0.0.0/0.
    monkeypatch.setenv("FERRYMAN_TRUSTED_PROXIES", value)
    with pytest.raises(ValidationError, match="not an address or range"):
        Settings()


def test_a_blob_read_fetches_eight_files_at_once_by_default(monkeypatch):
    monkeypatch.delenv("FERRYMAN_BLOB_READ_CONCURRENCY", raising=False)
    assert Settings().blob_read_concurrency == 8


@pytest.mark.parametrize("value", ["0", "65"])
def test_settings_reject_a_blob_read_concurrency_outside_1_to_64(monkeypatch, value):
    monkeypatch.setenv("FERRYMAN_BLOB_READ_CONCURRENCY", value)
    with pytest.raises(ValueError, match="blob_read_concurrency"):
        Settings()


def test_a_setting_left_under_the_old_name_stops_the_process(monkeypatch):
    # No fallback: a DATAROUTE_* variable is never read, and one left behind would silently take
    # its default, so Settings refuses to load and names it, never its value.
    monkeypatch.setenv("DATAROUTE_RUN_RETENTION_DAYS", "never-shown")

    with pytest.raises(ValidationError) as exc:
        Settings()

    assert "DATAROUTE_RUN_RETENTION_DAYS" in str(exc.value)
    assert "never-shown" not in "".join(traceback.format_exception(exc.value))


def test_the_old_name_check_names_each_variable_left(monkeypatch):
    from ferryman.config import refuse_old_names

    monkeypatch.setenv("DATAROUTE_DB_URL", "postgresql://localhost/dataroute")
    with pytest.raises(ValueError, match="DATAROUTE_DB_URL"):
        refuse_old_names()


def _sso(monkeypatch, **overrides):
    values = {
        "FERRYMAN_OIDC_ISSUER": "https://id.example.com",
        "FERRYMAN_OIDC_CLIENT_ID": "client",
        "FERRYMAN_OIDC_CLIENT_SECRET": "secret",
        "FERRYMAN_PUBLIC_URL": "https://ferryman.example.com",
        **overrides,
    }
    for name, value in values.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)


def test_single_sign_on_is_off_by_default_and_everyone_may_use_a_password():
    s = Settings()
    assert s.oidc_issuer is None and s.password_sign_in_emails is None
    assert s.oidc_name == "single sign-on"


def test_single_sign_on_settings_are_read(monkeypatch):
    _sso(monkeypatch, FERRYMAN_OIDC_NAME="Okta")
    s = Settings()
    assert (s.oidc_issuer, s.oidc_client_id, s.oidc_client_secret, s.oidc_name) == (
        "https://id.example.com",
        "client",
        "secret",
        "Okta",
    )


@pytest.mark.parametrize("missing", ["FERRYMAN_OIDC_ISSUER", "FERRYMAN_OIDC_CLIENT_ID", "FERRYMAN_OIDC_CLIENT_SECRET"])
def test_single_sign_on_needs_its_three_settings_together(monkeypatch, missing):
    _sso(monkeypatch, **{missing: None})
    with pytest.raises(ValidationError, match="together"):
        Settings()


def test_the_issuer_must_be_https(monkeypatch):
    _sso(monkeypatch, FERRYMAN_OIDC_ISSUER="http://id.example.com")
    with pytest.raises(ValidationError, match="https://"):
        Settings()


def test_single_sign_on_needs_the_public_url_it_sends_the_browser_back_to(monkeypatch):
    _sso(monkeypatch, FERRYMAN_PUBLIC_URL=None)
    with pytest.raises(ValidationError, match="public_url"):
        Settings()


def test_the_emails_kept_for_password_sign_in_are_read_as_stored_emails_are(monkeypatch):
    _sso(monkeypatch, FERRYMAN_PASSWORD_SIGN_IN_EMAILS=" Admin@Example.com ,ops@example.com,")
    assert Settings().password_sign_in_emails == ["admin@example.com", "ops@example.com"]


def test_limiting_passwords_without_single_sign_on_would_lock_everyone_else_out(monkeypatch):
    monkeypatch.setenv("FERRYMAN_PASSWORD_SIGN_IN_EMAILS", "admin@example.com")
    with pytest.raises(ValidationError, match="needs single sign-on"):
        Settings()


def test_an_empty_list_of_kept_emails_is_refused_not_read_as_nobody(monkeypatch):
    _sso(monkeypatch, FERRYMAN_PASSWORD_SIGN_IN_EMAILS=" , ")
    with pytest.raises(ValidationError, match="at least one email"):
        Settings()


def test_a_bad_single_sign_on_setting_does_not_print_the_client_secret(monkeypatch):
    _sso(monkeypatch, FERRYMAN_OIDC_CLIENT_SECRET="do-not-print-me", FERRYMAN_PUBLIC_URL=None)
    with pytest.raises(ValidationError) as failure:
        Settings()
    assert "do-not-print-me" not in str(failure.value)


def test_single_sign_on_settings_passed_empty_are_unset(monkeypatch):
    # docker-compose.release.yml passes each one whether or not .env names it.
    for name in ("FERRYMAN_OIDC_ISSUER", "FERRYMAN_OIDC_CLIENT_ID", "FERRYMAN_OIDC_CLIENT_SECRET"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("FERRYMAN_PASSWORD_SIGN_IN_EMAILS", "")
    s = Settings()
    assert not s.oidc_issuer and s.password_sign_in_emails is None


# #514: the check held one value, and docker-compose.yml committed another session secret and a
# Fernet key, so a deployment copied from it started with secrets anyone can read.
_REPO = Path(__file__).parents[2]
_SECRET_SETTINGS = {
    "FERRYMAN_API_SESSION_SECRET": PUBLISHED_SESSION_SECRETS,
    "FERRYMAN_SECRET_KEY": PUBLISHED_SECRET_KEYS,
}


def _committed(compose: str) -> list[tuple[str, str, dict]]:
    services = yaml.safe_load((_REPO / compose).read_text())["services"]
    return [
        (name, str(value), service["environment"])
        for service in services.values()
        if isinstance(service.get("environment"), dict)
        for name, value in service["environment"].items()
        if name in _SECRET_SETTINGS
    ]


def test_every_secret_the_development_compose_file_commits_is_refused():
    committed = _committed("docker-compose.yml")
    assert {name for name, _, _ in committed} == set(_SECRET_SETTINGS)
    for name, value, environment in committed:
        assert value in _SECRET_SETTINGS[name], f"{name} in docker-compose.yml is not in config.PUBLISHED_*"
        assert environment.get("FERRYMAN_ALLOW_PUBLISHED_SECRETS") == "true"


def test_the_release_compose_file_commits_no_secret_and_never_allows_a_published_one():
    for name, value, environment in _committed("docker-compose.release.yml"):
        assert value.startswith("${"), name
        assert "FERRYMAN_ALLOW_PUBLISHED_SECRETS" not in environment


@pytest.mark.parametrize("secret", sorted(PUBLISHED_SESSION_SECRETS))
def test_settings_refuse_a_published_session_secret(monkeypatch, secret):
    monkeypatch.setenv("FERRYMAN_API_SESSION_SECRET", secret)
    with pytest.raises(ValidationError, match="api_session_secret is a value published"):
        Settings()


@pytest.mark.parametrize("key", sorted(PUBLISHED_SECRET_KEYS))
def test_settings_refuse_a_published_secret_key_anywhere_in_the_list(monkeypatch, key):
    for value in (key, f"{Fernet.generate_key().decode()}, {key}"):
        monkeypatch.setenv("FERRYMAN_SECRET_KEY", value)
        with pytest.raises(ValidationError, match="secret_key holds a key published") as refused:
            Settings()
        assert key not in str(refused.value)


@pytest.mark.parametrize("key", sorted(PUBLISHED_SECRET_KEYS))
def test_settings_refuse_another_spelling_of_a_published_secret_key(monkeypatch, key):
    # From Copilot's review of #519: Fernet skips what isn't in its alphabet and, before
    # cryptography 51, read `/` for `_`, so the same key bytes have spellings a comparison of
    # strings let through.
    for spelling in (key.replace("_", "/").replace("-", "+"), f" {key[:10]}\n{key[10:]} "):
        assert spelling != key
        assert base64.urlsafe_b64decode(spelling) == base64.urlsafe_b64decode(key)
        monkeypatch.setenv("FERRYMAN_SECRET_KEY", spelling)
        with pytest.raises(ValidationError, match="secret_key holds a key published"):
            Settings()


def test_the_refusal_of_a_published_key_names_the_setting_its_rotation_needs(monkeypatch):
    monkeypatch.setenv("FERRYMAN_SECRET_KEY", next(iter(PUBLISHED_SECRET_KEYS)))
    with pytest.raises(ValidationError, match="allow_published_secrets for the rotation only"):
        Settings()


def test_a_malformed_secret_key_is_left_to_the_cipher_s_own_error(monkeypatch):
    monkeypatch.setenv("FERRYMAN_SECRET_KEY", "not a key")
    assert Settings().secret_key == "not a key"


def test_the_development_flag_lets_published_secrets_through_and_says_so(monkeypatch, mocker):
    monkeypatch.setenv("FERRYMAN_API_SESSION_SECRET", "dev-session-secret-change-me")
    monkeypatch.setenv("FERRYMAN_SECRET_KEY", next(iter(PUBLISHED_SECRET_KEYS)))
    monkeypatch.setenv("FERRYMAN_ALLOW_PUBLISHED_SECRETS", "true")
    log = mocker.patch("ferryman.config.log")

    Settings().warn_of_published_secrets()

    assert "FERRYMAN_ALLOW_PUBLISHED_SECRETS is on" in log.warning.call_args.args[0]


def test_private_secrets_start_without_the_flag_and_without_a_warning(monkeypatch, mocker):
    monkeypatch.setenv("FERRYMAN_API_SESSION_SECRET", "a-real-deployment-secret")
    monkeypatch.setenv("FERRYMAN_SECRET_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("FERRYMAN_ALLOW_PUBLISHED_SECRETS", raising=False)
    log = mocker.patch("ferryman.config.log")

    Settings().warn_of_published_secrets()

    log.warning.assert_not_called()
