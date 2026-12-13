import base64
import ipaddress
import logging
import os
import socket
from typing import Annotated

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode

from ferryman.logs import LogFormat

log = logging.getLogger(__name__)

# Values this repository has published: the session secret that was once the default, and the
# development compose file's session secret and Fernet key. Anyone can read them, so no process
# starts with one unless allow_published_secrets says the deployment is a development stack.
# tests/test_config.py fails when docker-compose.yml holds one that isn't here.
PUBLISHED_SESSION_SECRETS = frozenset({"dev-insecure-change-me", "dev-session-secret-change-me"})
PUBLISHED_SECRET_KEYS = frozenset({"YmPfRuBOdxtRKekq2EmPeEKp5A4P7l4ELIxcWAS2_Gk="})


def _key_bytes(key: str) -> bytes | None:
    try:
        return base64.urlsafe_b64decode(key.strip())
    except ValueError:
        return None


def refuse_old_names() -> None:
    # The settings were DATAROUTE_* before the rename, and are never read under that name. One
    # left behind would silently take its default (a shorter run retention, no trusted proxy).
    old = sorted(name for name in os.environ if name.upper().startswith("DATAROUTE_"))
    if old:
        raise ValueError(f"rename these to FERRYMAN_*, which replaced DATAROUTE_*: {', '.join(old)}")


class Settings(BaseSettings):
    db_url: str = "postgresql://localhost/ferryman"
    # Read when Settings is created, not when the module loads: a host renamed since the
    # process started would otherwise keep its old name as its worker id.
    worker_id: str = Field(default_factory=lambda: socket.gethostname())
    # Positive, each of them: a negative scheduler interval ended the scheduler after one tick
    # (time.sleep refuses it, outside the loop's handler), and a poll interval of 0 had an idle
    # worker query the queue without pause.
    # Rows staged at a time, and held in the worker's memory until they are: each batch is a
    # round trip or more to the destination, so a small one is slow to a distant server.
    batch_size: int = Field(default=20_000, gt=0)
    worker_poll_interval_seconds: int = Field(default=5, gt=0)
    scheduler_interval_seconds: int = Field(default=10, gt=0)
    stale_claim_threshold_seconds: int = Field(default=600, gt=0)  # 10 minutes
    # How often a running worker refreshes its claim. At most half the threshold above, so one
    # late beat never has the scheduler re-queue a live run for a second worker. The worker
    # reads this and the scheduler the threshold: set both on both.
    worker_heartbeat_seconds: int = Field(default=30, gt=0)
    # Fernet keys for the encrypted `secrets` table (secrets.build_fernet). None: no stored
    # secret can be read or written.
    secret_key: str | None = None
    # Signing key for API session cookies (FERRYMAN_API_SESSION_SECRET). No default: the
    # API refuses to start without one, since a known key lets anyone forge any session.
    api_session_secret: str | None = None
    api_session_max_age_seconds: int = 12 * 3600
    # Requests one API key may make a minute, per API process; 0 lets a key make any number.
    # Meant to stop a runaway script, not to contain a leaked key. Capped because the limiter
    # keeps one timestamp per request in the window, per key.
    api_key_rate_limit: int = Field(default=600, ge=0, le=10_000)
    # The proxies in front of the API (addresses or ranges, comma-separated) whose
    # X-Forwarded-For it believes. Every hop must be listed: the client is the first address,
    # from the right, that isn't one of them. The sign-in limit and API keys' allowed
    # addresses use that client. Never list a range a client can send from.
    trusted_proxies: Annotated[list[str], NoDecode] = ["127.0.0.1"]
    # Secure cookie flag; set false only for plain-http local development.
    api_session_https_only: bool = True
    # Lets destination connections use Ferryman's own database server (never sources, and
    # never the schema holding Ferryman's tables). Deployment-wide and read from the
    # environment, so the API and the worker agree; off by default.
    allow_control_plane_destination: bool = False
    # Lets a process start with a secret this repository has published (PUBLISHED_*): for the
    # development compose file alone, which sets it. Every process that starts with it on says
    # so in its log. Off by default.
    allow_published_secrets: bool = False
    # Where the worker and the scheduler answer /livez and /readyz. Internal only: nothing
    # routes to it, unlike the API's port, which the web image proxies under /api.
    ops_port: int = Field(default=9110, ge=1, le=65535)
    # How many of a Blob Storage folder's files a read fetches at once, each over a kept-open
    # connection of its own; their rows still go on in the folder's order. 1 reads one by one.
    blob_read_concurrency: int = Field(default=8, ge=1, le=64)
    # How long one run may take before the worker stops it and records it FAILED (retried
    # like any failure); a pipeline can set its own. 24 hours by default, so a run stuck in a
    # connector call can't hold its pipeline forever.
    run_timeout_seconds: int = Field(default=86_400, gt=0)
    # How many days of run history and audit log the scheduler keeps; 0 keeps everything. A
    # pipeline's latest run and the run holding its checkpoint are kept whatever their age.
    # The audit log is kept unless a deployment chooses otherwise.
    run_retention_days: int = Field(default=90, ge=0)
    # How long a job run may wait on something only a person can end (a paused pipeline, a
    # paused or disabled connection) before its job's alert channels hear of it. 0: never. Read
    # by the scheduler.
    job_waiting_alert_seconds: int = Field(default=3600, ge=0)
    audit_retention_days: int = Field(default=0, ge=0)
    # Where people open the web app (https://ferryman.example.com), so an alert can link to
    # its pipeline. Unset, alerts carry no link. Read by the scheduler, which sends them, and
    # by the API for single sign-on, which needs it.
    public_url: str | None = None
    # Single sign-on through an OpenID Connect provider: its issuer (https, exactly as its
    # discovery document names it), and the client registered there for Ferryman, whose redirect
    # URI is public_url + /api/auth/sso/callback. All three or none; read by the API.
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: str | None = None
    # What the sign-in button calls the provider: "Sign in with <name>".
    oidc_name: str = Field(default="single sign-on", min_length=1, max_length=40)
    # The only emails that may still sign in with a password once single sign-on is set up
    # (comma-separated): the accounts kept for when the provider is down. Unset, everyone may.
    password_sign_in_emails: Annotated[list[str] | None, NoDecode] = None
    # "json" for a log collector (the images set it); "text" for a terminal.
    log_format: LogFormat = "text"

    # hide_input_in_errors: a validation error becomes the crash log entry, and pydantic's
    # included every input value, FERRYMAN_SECRET_KEY and the session secret among them.
    model_config = {"env_prefix": "FERRYMAN_", "hide_input_in_errors": True}

    @model_validator(mode="before")
    @classmethod
    def _no_old_names(cls, data):
        refuse_old_names()
        return data

    @field_validator("trusted_proxies", mode="before")
    @classmethod
    def _addresses(cls, value):
        items = value.split(",") if isinstance(value, str) else value
        out = []
        for item in (i.strip() for i in items):
            if not item:
                continue
            try:
                out.append(str(ipaddress.ip_network(item, strict=False)))
            except ValueError:
                raise ValueError(f"trusted_proxies: {item!r} is not an address or range") from None
        return out

    @field_validator("password_sign_in_emails", mode="before")
    @classmethod
    def _emails(cls, value):
        # Empty is unset, as a compose file passes a variable nobody gave.
        if value is None or value == "":
            return None
        items = value.split(",") if isinstance(value, str) else value
        # As stored emails are (schemas.Email): trimmed and lowercase.
        emails = [i.strip().lower() for i in items if i.strip()]
        if not emails:
            raise ValueError("password_sign_in_emails: name at least one email, or leave it unset")
        return emails

    @model_validator(mode="after")
    def _single_sign_on_is_whole(self) -> "Settings":
        given = [self.oidc_issuer, self.oidc_client_id, self.oidc_client_secret]
        if any(given) and not all(given):
            raise ValueError("set oidc_issuer, oidc_client_id and oidc_client_secret together, or none of them")
        if self.oidc_issuer:
            if not self.oidc_issuer.startswith("https://"):
                raise ValueError("oidc_issuer must start with https://")
            # The provider sends the browser back to a URL built from it.
            if not self.public_url:
                raise ValueError("single sign-on needs public_url, where people open the web app")
        # Without a provider it would leave everyone else no way in at all.
        elif self.password_sign_in_emails is not None:
            raise ValueError("password_sign_in_emails needs single sign-on (oidc_issuer) set up")
        return self

    @model_validator(mode="after")
    def _no_published_secret(self) -> "Settings":
        if self.allow_published_secrets:
            return self
        if self.api_session_secret in PUBLISHED_SESSION_SECRETS:
            raise ValueError(
                "api_session_secret is a value published in Ferryman's repository: set a private random one, "
                "since anyone who knows it can sign in as any user"
            )
        # Compared as the bytes Fernet would use: it skips characters outside the alphabet and,
        # before cryptography 51, read `+/` for `-_`, so one key has many spellings. A malformed
        # key is build_fernet's.
        published = {_key_bytes(key) for key in PUBLISHED_SECRET_KEYS}
        if any(_key_bytes(part) in published for part in (self.secret_key or "").split(",")):
            raise ValueError(
                "secret_key holds a key published in Ferryman's repository: anyone can read what it encrypts. "
                "To move off it, put a private key first in the list, set allow_published_secrets for the "
                "rotation only, run ferryman-rotate-secrets, then take out the published key and that setting"
            )
        return self

    def warn_of_published_secrets(self) -> None:
        if self.allow_published_secrets:
            log.warning(
                "FERRYMAN_ALLOW_PUBLISHED_SECRETS is on: this process accepts the session secret and "
                "encryption key published in Ferryman's repository. For development only."
            )

    @model_validator(mode="after")
    def _heartbeat_inside_stale_threshold(self) -> "Settings":
        if self.worker_heartbeat_seconds * 2 > self.stale_claim_threshold_seconds:
            raise ValueError("worker_heartbeat_seconds must be at most half of stale_claim_threshold_seconds")
        return self
