import base64
import hashlib
import http.client
import json
import logging
import secrets
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import SplitResult, quote, urlencode, urlsplit

import jwt
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from ferryman.api.schemas import SignInEmail
from ferryman.config import Settings
from ferryman.connectors.endpoints import UnresolvedHost, check_endpoint, pinned_opener
from ferryman.db.models.user import User
from ferryman.errors import PipelineConfigError, SsoRefused

log = logging.getLogger(__name__)

CALLBACK_ROUTE = "/auth/sso/callback"
# As the browser reaches it: the web image serves the API under /api.
CALLBACK_PATH = "/api" + CALLBACK_ROUTE
SESSION_KEY = "sso"
_TIMEOUT_SECONDS = 10
_MAX_ANSWER_BYTES = 1 << 20
_CACHE_SECONDS = 3600
# Signed with the provider's private key only. Never HS*, whose key would be the client secret,
# and never "none".
_ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA")
_RSA_ALGORITHMS = tuple(a for a in _ALGORITHMS if a[:2] in ("RS", "PS"))
_CLOCK_LEEWAY_SECONDS = 60
# As the stored one is: trimmed and lowercase.
_EMAIL = TypeAdapter(SignInEmail)
# The provider's own word for a refusal (RFC 6749 4.1.2.1 and 5.2, OpenID Connect Core 3.1.2.6),
# which the log may repeat. Anything else it sends is left out: a description can quote the
# request, and the callback's `error` is whatever the address says.
_ERROR_CODES = frozenset(
    {
        "invalid_request",
        "invalid_client",
        "invalid_grant",
        "unauthorized_client",
        "unsupported_grant_type",
        "unsupported_response_type",
        "invalid_scope",
        "access_denied",
        "server_error",
        "temporarily_unavailable",
        "interaction_required",
        "login_required",
        "account_selection_required",
        "consent_required",
        "invalid_request_uri",
        "invalid_request_object",
        "request_not_supported",
        "request_uri_not_supported",
        "registration_not_supported",
    }
)

# What the sign-in page is told when a single sign-on doesn't end in a session. A code, never
# the provider's words: the page is public.
NO_ACCOUNT = "no_account"
UNVERIFIED = "unverified"
DENIED = "denied"
FAILED = "failed"


def _split(url: str) -> SplitResult:
    try:
        return urlsplit(url)
    except ValueError as exc:
        raise SsoRefused(FAILED, f"the identity provider gave a URL that can't be read: {exc}") from exc


def fetch_json(url: str, *, form: dict[str, str] | None = None, headers: dict[str, str] | None = None) -> dict:
    # The provider is the operator's choice, not a user's, but it is reached as alert webhooks
    # are: HTTPS only, the host checked, the connection made to the address checked, no redirect.
    parts = _split(url)
    if parts.scheme != "https" or not parts.hostname:
        raise SsoRefused(
            FAILED, f"the identity provider gave a URL that is not https: {parts.scheme}://{parts.hostname}"
        )
    try:
        endpoint = check_endpoint(parts.hostname, parts.port or 443)
    # ValueError: a port that isn't one.
    except (PipelineConfigError, UnresolvedHost, ValueError) as exc:
        raise SsoRefused(FAILED, f"the identity provider's host {parts.hostname} can't be used: {exc}") from exc
    request = urllib.request.Request(
        url,
        data=urlencode(form).encode() if form is not None else None,
        method="POST" if form is not None else "GET",
        headers={"Accept": "application/json", "User-Agent": "Ferryman-sso", **(headers or {})},
    )
    opener = pinned_opener(parts.hostname, endpoint)
    try:
        with opener.open(request, timeout=_TIMEOUT_SECONDS) as response:
            body = response.read(_MAX_ANSWER_BYTES + 1)
    except urllib.error.HTTPError as exc:
        # The status, the host and the provider's error code, when it is one of the standard's:
        # a token endpoint's error body can repeat the code sent, so nothing else of it.
        named = _error_code(exc)
        raise SsoRefused(
            FAILED, f"{parts.hostname} answered HTTP {exc.code}" + (f" ({named})" if named else "")
        ) from exc
    # HTTPException: an answer cut short, or a path no request can carry.
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
        raise SsoRefused(FAILED, f"{parts.hostname} could not be reached: {getattr(exc, 'reason', exc)}") from exc
    if len(body) > _MAX_ANSWER_BYTES:
        raise SsoRefused(FAILED, f"{parts.hostname} answered with more than {_MAX_ANSWER_BYTES} bytes")
    try:
        answer = json.loads(body)
    # RecursionError: lists within lists, thousands deep.
    except (ValueError, RecursionError) as exc:
        raise SsoRefused(FAILED, f"{parts.hostname} did not answer with JSON") from exc
    if not isinstance(answer, dict):
        raise SsoRefused(FAILED, f"{parts.hostname} did not answer with a JSON object")
    return answer


def _error_code(exc: urllib.error.HTTPError) -> str | None:
    # HTTPException: a body cut short (IncompleteRead) is neither a ValueError nor an OSError.
    try:
        answer = json.loads(exc.read(_MAX_ANSWER_BYTES))
    except (ValueError, RecursionError, OSError, http.client.HTTPException):
        return None
    code = answer.get("error") if isinstance(answer, dict) else None
    return code if isinstance(code, str) and code in _ERROR_CODES else None


@dataclass
class Provider:
    issuer: str
    client_id: str
    client_secret: str
    name: str
    public_url: str
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _metadata: tuple[float, dict] | None = field(default=None, repr=False)
    _keys: tuple[float, jwt.PyJWKSet] | None = field(default=None, repr=False)

    @property
    def redirect_uri(self) -> str:
        return self.public_url + CALLBACK_PATH

    def metadata(self) -> dict:
        with self._lock:
            if self._metadata is not None and time.monotonic() - self._metadata[0] < _CACHE_SECONDS:
                return self._metadata[1]
        found = fetch_json(self.issuer.rstrip("/") + "/.well-known/openid-configuration")
        # OpenID Connect Discovery 4.3: the issuer named must be the one asked, exactly, or
        # another party's endpoints and keys would be taken for this one's.
        if found.get("issuer") != self.issuer:
            raise SsoRefused(FAILED, "the identity provider's discovery document names another issuer")
        for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            value = found.get(name)
            if not isinstance(value, str) or _split(value).scheme != "https":
                raise SsoRefused(FAILED, f"the identity provider's discovery document has no https {name}")
        with self._lock:
            self._metadata = (time.monotonic(), found)
        return found

    def keys(self, *, fresh: bool = False) -> jwt.PyJWKSet:
        with self._lock:
            if not fresh and self._keys is not None and time.monotonic() - self._keys[0] < _CACHE_SECONDS:
                return self._keys[1]
        try:
            found = jwt.PyJWKSet.from_dict(fetch_json(self.metadata()["jwks_uri"]))
        # TypeError: PyJWT looks a key's algorithm up as it came, whatever it is.
        except (jwt.PyJWTError, TypeError) as exc:
            raise SsoRefused(FAILED, f"the identity provider's signing keys can't be read: {exc}") from exc
        with self._lock:
            self._keys = (time.monotonic(), found)
        return found


def provider_from(settings: Settings) -> Provider | None:
    if not settings.oidc_issuer:
        return None
    # Settings requires the other three whenever the issuer is set.
    return Provider(
        issuer=settings.oidc_issuer,
        client_id=settings.oidc_client_id or "",
        client_secret=settings.oidc_client_secret or "",
        name=settings.oidc_name,
        public_url=(settings.public_url or "").rstrip("/"),
    )


def methods(provider: Provider | None, password_emails: frozenset[str] | None) -> dict:
    return {
        "password": "all" if password_emails is None else "limited",
        "sso": provider.name if provider is not None else None,
    }


def local_path(value: str | None) -> str:
    # Where to land after signing in: a path of this app only. Anything that a browser could
    # read as another site (//host, /\host, a scheme) lands on the front page.
    if (
        not value
        or not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        return "/"
    return value


def _challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def begin(provider: Provider, session: dict, next_path: str | None) -> str:
    # Authorization code flow with PKCE. The state ties the answer to this browser's session
    # cookie, the nonce ties the ID token to this request, and the verifier makes a stolen code
    # useless without the cookie.
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    endpoint = provider.metadata()["authorization_endpoint"]
    session[SESSION_KEY] = {"state": state, "nonce": nonce, "verifier": verifier, "next": local_path(next_path)}
    query = urlencode(
        {
            "response_type": "code",
            "client_id": provider.client_id,
            "redirect_uri": provider.redirect_uri,
            "scope": "openid email",
            "state": state,
            "nonce": nonce,
            "code_challenge": _challenge(verifier),
            "code_challenge_method": "S256",
        }
    )
    return f"{endpoint}{'&' if '?' in endpoint else '?'}{query}"


def _exchange(provider: Provider, code: str, verifier: str) -> str:
    metadata = provider.metadata()
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": provider.redirect_uri,
        "code_verifier": verifier,
    }
    headers = {}
    # client_secret_basic is the default when the provider lists none (Discovery 3).
    supported = metadata.get("token_endpoint_auth_methods_supported")
    if not isinstance(supported, list) or not supported or "client_secret_basic" in supported:
        # RFC 6749 2.3.1: each part form-encoded before the pair is base64'd.
        pair = f"{quote(provider.client_id, safe='')}:{quote(provider.client_secret, safe='')}"
        headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
    else:
        form["client_id"] = provider.client_id
        form["client_secret"] = provider.client_secret
    answer = fetch_json(metadata["token_endpoint"], form=form, headers=headers)
    token = answer.get("id_token")
    if not isinstance(token, str) or not token.isascii():
        raise SsoRefused(FAILED, "the identity provider's token answer has no id_token")
    return token


def _signing_key(provider: Provider, token: str) -> jwt.PyJWK:
    try:
        kid = jwt.get_unverified_header(token).get("kid")
    except jwt.PyJWTError as exc:
        raise SsoRefused(FAILED, f"the ID token can't be read: {exc}") from exc
    # A key id the cached set lacks is a key the provider rotated in: read the set once more.
    for fresh in (False, True):
        candidates = [k for k in provider.keys(fresh=fresh).keys if k.public_key_use in (None, "sig")]
        matching = [k for k in candidates if k.key_id == kid] if kid is not None else candidates
        if len(matching) == 1:
            return matching[0]
    raise SsoRefused(FAILED, "the ID token is signed with a key the identity provider doesn't list")


def _verifying(key: jwt.PyJWK) -> tuple[Any, list[str]]:
    # A key need not name its algorithm (RFC 7517 4.4), and Microsoft Entra's don't. PyJWT takes
    # an RSA key that names none for RS256 alone and refuses a token signed any other way with
    # it, so such a key is handed over bare, for whichever RSA algorithm the token names. Any
    # other key's algorithm follows from the key (a curve has one), and one that names its own
    # is held to it.
    if key.key_type == "RSA" and not key._jwk_data.get("alg"):
        return key.key, list(_RSA_ALGORITHMS)
    return key, list(_ALGORITHMS)


def _claims(provider: Provider, token: str, nonce: str) -> dict:
    key, algorithms = _verifying(_signing_key(provider, token))
    try:
        claims = jwt.decode(
            token,
            key=key,
            algorithms=algorithms,
            audience=provider.client_id,
            issuer=provider.issuer,
            leeway=_CLOCK_LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except jwt.PyJWTError as exc:
        raise SsoRefused(FAILED, f"the ID token was refused: {type(exc).__name__}: {exc}") from exc
    if not _same(str(claims.get("nonce", "")), nonce):
        raise SsoRefused(FAILED, "the ID token's nonce is not this sign-in's")
    # OpenID Connect Core 3.1.3.7: an azp, when the token has one, names us, and with several
    # audiences it must have one.
    azp = claims.get("azp")
    several = isinstance(claims.get("aud"), list) and len(claims["aud"]) > 1
    if (azp is not None and azp != provider.client_id) or (several and azp is None):
        raise SsoRefused(FAILED, "the ID token was issued to another client")
    return claims


def _same(ours: str, theirs: str) -> bool:
    # As bytes: compare_digest raises on a str that isn't ASCII, and `theirs` is the request's.
    # surrogatepass: JSON can hold half a character, which UTF-8 has no bytes for.
    return secrets.compare_digest(ours.encode(errors="surrogatepass"), theirs.encode(errors="surrogatepass"))


class CallbackQueryFilter(logging.Filter):
    # On uvicorn's access logger. The callback's query holds the provider's code and the state:
    # each works once and neither signs anyone in alone, but they are sign-in values and the
    # access log is read by more people than sign in.
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if (
            isinstance(args, tuple)
            and len(args) == 5
            and isinstance(args[2], str)
            and args[2].startswith(CALLBACK_ROUTE + "?")
        ):
            record.args = (*args[:2], CALLBACK_ROUTE + "?[redacted]", *args[3:])
        return True


def finish(
    db: Session, provider: Provider, session: dict, *, code: str | None, state: str | None, error: str | None
) -> tuple[User, str]:
    pending = session.pop(SESSION_KEY, None)
    if not isinstance(pending, dict) or not state or not _same(str(pending.get("state", "")), state):
        raise SsoRefused(FAILED, "the answer matches no sign-in this browser started")
    if error is not None:
        named = f" ({error})" if error in _ERROR_CODES else ""
        raise SsoRefused(
            DENIED if error == "access_denied" else FAILED, f"the identity provider answered with an error{named}"
        )
    if not code:
        raise SsoRefused(FAILED, "the identity provider's answer has no code")
    claims = _claims(provider, _exchange(provider, code, pending["verifier"]), pending["nonce"])
    email = claims.get("email")
    if not isinstance(email, str) or not email.strip():
        raise SsoRefused(UNVERIFIED, "the ID token has no email claim")
    # Users are matched by email, so an address the provider says it never verified could be
    # anyone's. A provider that doesn't send the claim at all (Microsoft Entra) is taken at its
    # word: the issuer is one the operator chose. Some send the claim as a string.
    verified = claims.get("email_verified")
    if verified is False or (isinstance(verified, str) and verified.strip().lower() == "false"):
        raise SsoRefused(UNVERIFIED, "the identity provider has not verified this email")
    try:
        email = _EMAIL.validate_python(email)
    except ValidationError:
        # The database can't be asked for half a character or a zero character, and no user has one.
        raise SsoRefused(NO_ACCOUNT, "the identity provider gave an email that is not one") from None
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        raise SsoRefused(NO_ACCOUNT, "no user has the email the identity provider gave")
    return user, local_path(pending.get("next"))


def refused(provider: Provider, exc: SsoRefused) -> str:
    # The reason stays in the log; the sign-in page, which anyone can open, gets the code.
    log.warning("single sign-on ended in no session (%s): %s", exc.code, exc)
    return f"{provider.public_url}/?{urlencode({'sso_error': exc.code})}"


def landing(provider: Provider, path: str) -> str:
    return provider.public_url + path
