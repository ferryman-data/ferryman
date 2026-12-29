import base64
import hashlib
import http.client
import io
import json
import logging
import time
import urllib.error
from email.message import Message
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from sqlalchemy import select
from sqlalchemy.orm import Session
from tests.api.conftest import login

from ferryman.api import sso
from ferryman.api.app import create_app
from ferryman.db.models.audit import AuditEvent
from ferryman.errors import SsoRefused

ISSUER = "https://id.example.com/tenant"
CLIENT_ID = "ferryman-client"
CLIENT_SECRET = "s3cret/with:odd chars"
PUBLIC_URL = "https://ferryman.example.com"


def _jwk(key, kid: str) -> dict:
    data = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    return {**data, "kid": kid, "use": "sig", "alg": "RS256"}


class FakeProvider:
    # An OpenID Connect provider as sso.fetch_json sees one: discovery, keys and the token
    # endpoint. A test changes its fields to make it answer wrongly.
    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "key-1"
        self.jwks = {"keys": [_jwk(self.key, self.kid)]}
        self.metadata = {
            "issuer": ISSUER,
            "authorization_endpoint": f"{ISSUER}/authorize",
            "token_endpoint": f"{ISSUER}/token",
            "jwks_uri": f"{ISSUER}/keys",
        }
        self.claims: dict = {"email": "a@b.com", "email_verified": True}
        self.algorithm = "RS256"
        self.signing_key = self.key
        self.nonce: str | None = None
        self.challenge: str | None = None
        self.calls: list[tuple[str, dict | None, dict | None]] = []

    def authorize(self, url: str) -> dict:
        # What the provider keeps when the browser arrives: the nonce and the PKCE challenge.
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        self.nonce = query["nonce"]
        self.challenge = query["code_challenge"]
        return query

    def token(self) -> str:
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": CLIENT_ID,
            "sub": "subject-1",
            "iat": now,
            "exp": now + 300,
            "nonce": self.nonce,
            **self.claims,
        }
        return jwt.encode(claims, self.signing_key, algorithm=self.algorithm, headers={"kid": self.kid})

    def fetch(self, url, *, form=None, headers=None):
        self.calls.append((url, form, headers))
        if url == f"{ISSUER}/.well-known/openid-configuration":
            return self.metadata
        if url == self.metadata["jwks_uri"]:
            return self.jwks
        if url == self.metadata["token_endpoint"]:
            verifier = form["code_verifier"]
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            assert challenge == self.challenge
            assert form["code"] == "the-code"
            assert form["redirect_uri"] == f"{PUBLIC_URL}/api/auth/sso/callback"
            return {"id_token": self.token(), "access_token": "unused", "token_type": "Bearer"}
        raise AssertionError(f"unexpected request to {url}")


@pytest.fixture
def idp(monkeypatch):
    fake = FakeProvider()
    monkeypatch.setattr(sso, "fetch_json", fake.fetch)
    return fake


@pytest.fixture
def sso_env(monkeypatch):
    monkeypatch.setenv("FERRYMAN_OIDC_ISSUER", ISSUER)
    monkeypatch.setenv("FERRYMAN_OIDC_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("FERRYMAN_OIDC_CLIENT_SECRET", CLIENT_SECRET)
    monkeypatch.setenv("FERRYMAN_OIDC_NAME", "Example ID")
    monkeypatch.setenv("FERRYMAN_PUBLIC_URL", PUBLIC_URL + "/")


@pytest.fixture
def sso_client(sso_env, idp, new_client, api_engine, fernet_key):
    return new_client(app=create_app(engine=api_engine, session_secret="test-secret", secret_key=fernet_key))


def _start(client, idp, **params) -> dict:
    r = client.get("/auth/sso/start", params=params, follow_redirects=False)
    assert r.status_code == 303, r.text
    assert r.headers["location"].startswith(f"{ISSUER}/authorize?")
    return idp.authorize(r.headers["location"])


def _callback(client, **params):
    return client.get("/auth/sso/callback", params=params, follow_redirects=False)


def _finish(client, idp, **start):
    query = _start(client, idp, **start)
    return _callback(client, code="the-code", state=query["state"])


def _refused(response) -> str:
    assert response.status_code == 303
    location = urlsplit(response.headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == f"{PUBLIC_URL}/"
    return parse_qs(location.query)["sso_error"][0]


def test_the_sign_in_page_is_told_what_is_offered(client, sso_client):
    assert client.get("/auth/methods").json() == {"password": "all", "sso": None}
    assert sso_client.get("/auth/methods").json() == {"password": "all", "sso": "Example ID"}


def test_without_a_provider_the_sso_routes_are_not_there(client):
    assert client.get("/auth/sso/start", follow_redirects=False).status_code == 404
    assert client.get("/auth/sso/callback", follow_redirects=False).status_code == 404


def test_start_sends_the_browser_to_the_provider_with_state_nonce_and_pkce(sso_client, idp):
    query = _start(sso_client, idp)
    assert query["response_type"] == "code"
    assert query["client_id"] == CLIENT_ID
    assert query["redirect_uri"] == f"{PUBLIC_URL}/api/auth/sso/callback"
    assert query["scope"] == "openid email"
    assert query["code_challenge_method"] == "S256"
    assert len(query["state"]) >= 32 and len(query["nonce"]) >= 32 and len(query["code_challenge"]) == 43


def test_a_user_with_that_email_is_signed_in_and_sent_to_the_app(sso_client, idp, user, api_engine):
    r = _finish(sso_client, idp)
    assert r.status_code == 303
    assert r.headers["location"] == f"{PUBLIC_URL}/"
    me = sso_client.get("/me")
    assert me.status_code == 200 and me.json()["email"] == user.email
    with Session(api_engine) as s:
        event = s.scalars(select(AuditEvent).where(AuditEvent.action == "auth.login")).one()
    assert event.detail == {"method": "sso"}


def test_a_password_sign_in_is_recorded_as_one(client, user, api_engine):
    login(client, user)
    with Session(api_engine) as s:
        event = s.scalars(select(AuditEvent).where(AuditEvent.action == "auth.login")).one()
    assert event.detail == {"method": "password"}


def test_the_email_is_matched_as_sign_in_matches_it(sso_client, idp, user):
    idp.claims["email"] = "  A@B.com "
    assert _finish(sso_client, idp).headers["location"] == f"{PUBLIC_URL}/"
    assert sso_client.get("/me").json()["email"] == user.email


def test_a_provider_that_sends_no_email_verified_claim_is_taken_at_its_word(sso_client, idp, user):
    del idp.claims["email_verified"]
    assert _finish(sso_client, idp).headers["location"] == f"{PUBLIC_URL}/"


def test_signing_in_lands_on_the_path_asked_for(sso_client, idp, user):
    r = _finish(sso_client, idp, next="/pipelines/new?step=2")
    assert r.headers["location"] == f"{PUBLIC_URL}/pipelines/new?step=2"


@pytest.mark.parametrize(
    "path", ["//evil.example", "https://evil.example/", "/\\evil.example", "evil", "/a\nb", "", None]
)
def test_only_a_path_of_this_app_is_landed_on(path):
    assert sso.local_path(path) == "/"


def test_a_path_of_this_app_is_kept():
    assert sso.local_path("/runs?status=FAILED") == "/runs?status=FAILED"


def test_an_email_no_user_has_is_refused_and_nobody_is_created(sso_client, idp, user, api_engine):
    idp.claims["email"] = "stranger@b.com"
    assert _refused(_finish(sso_client, idp)) == "no_account"
    assert sso_client.get("/me").status_code == 401


@pytest.mark.parametrize("claim", [False, "false", "False", " FALSE "])
def test_an_unverified_email_is_refused(sso_client, idp, user, claim):
    idp.claims["email_verified"] = claim
    assert _refused(_finish(sso_client, idp)) == "unverified"
    assert sso_client.get("/me").status_code == 401


def test_a_token_without_an_email_is_refused(sso_client, idp, user):
    del idp.claims["email"]
    assert _refused(_finish(sso_client, idp)) == "unverified"


def test_an_answer_with_another_state_is_refused(sso_client, idp, user):
    _start(sso_client, idp)
    assert _refused(_callback(sso_client, code="the-code", state="not-the-state")) == "failed"
    assert sso_client.get("/me").status_code == 401


def test_an_answer_to_a_sign_in_this_browser_never_started_is_refused(sso_client, idp, user, new_client, sso_env):
    query = _start(sso_client, idp)
    other = new_client(app=sso_client.app)
    assert _refused(_callback(other, code="the-code", state=query["state"])) == "failed"
    assert other.get("/me").status_code == 401


def test_a_state_works_once(sso_client, idp, user):
    query = _start(sso_client, idp)
    assert _callback(sso_client, code="the-code", state=query["state"]).headers["location"] == f"{PUBLIC_URL}/"
    sso_client.post("/auth/logout")
    assert _refused(_callback(sso_client, code="the-code", state=query["state"])) == "failed"


def test_a_sign_in_the_person_declined_says_so(sso_client, idp, user):
    query = _start(sso_client, idp)
    assert _refused(_callback(sso_client, error="access_denied", state=query["state"])) == "denied"


def test_any_other_error_from_the_provider_is_a_failure(sso_client, idp, user):
    query = _start(sso_client, idp)
    assert _refused(_callback(sso_client, error="server_error", state=query["state"])) == "failed"


def _other_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.mark.parametrize(
    "tamper",
    [
        lambda idp: idp.claims.update(iss="https://id.example.com/another"),
        lambda idp: idp.claims.update(aud="another-client"),
        lambda idp: idp.claims.update(aud=[CLIENT_ID, "another-client"], azp="another-client"),
        lambda idp: idp.claims.update(aud=[CLIENT_ID, "another-client"]),
        lambda idp: idp.claims.update(azp="another-client"),
        lambda idp: idp.claims.update(aud=[CLIENT_ID], azp="another-client"),
        lambda idp: idp.claims.update(exp=int(time.time()) - 3600),
        lambda idp: idp.claims.update(nonce="another-sign-in's"),
        lambda idp: setattr(idp, "signing_key", _other_key()),
        # The classic confusion: a token signed with the client secret as an HMAC key.
        lambda idp: (setattr(idp, "algorithm", "HS256"), setattr(idp, "signing_key", CLIENT_SECRET.encode() * 3)),
    ],
    ids=[
        "issuer",
        "audience",
        "azp",
        "several audiences and no azp",
        "one audience, another's azp",
        "a list of one audience, another's azp",
        "expired",
        "nonce",
        "another key",
        "hs256",
    ],
)
def test_a_token_that_does_not_check_out_signs_nobody_in(sso_client, idp, user, tamper):
    query = _start(sso_client, idp)
    tamper(idp)
    assert _refused(_callback(sso_client, code="the-code", state=query["state"])) == "failed"
    assert sso_client.get("/me").status_code == 401


def test_several_audiences_are_accepted_when_the_token_was_made_for_us(sso_client, idp, user):
    idp.claims.update(aud=[CLIENT_ID, "another-client"], azp=CLIENT_ID)
    assert _finish(sso_client, idp).headers["location"] == f"{PUBLIC_URL}/"


def test_an_unsigned_token_signs_nobody_in(sso_client, idp, user, monkeypatch):
    query = _start(sso_client, idp)
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": CLIENT_ID, "sub": "s", "iat": now, "exp": now + 300, "nonce": idp.nonce}
    unsigned = jwt.encode({**claims, "email": user.email}, None, algorithm="none", headers={"kid": idp.kid})
    monkeypatch.setattr(idp, "token", lambda: unsigned)
    assert _refused(_callback(sso_client, code="the-code", state=query["state"])) == "failed"
    assert sso_client.get("/me").status_code == 401


def test_a_key_the_provider_rotated_in_is_read_once_more(sso_client, idp, user):
    assert _finish(sso_client, idp).headers["location"] == f"{PUBLIC_URL}/"
    sso_client.post("/auth/logout")
    idp.key = idp.signing_key = _other_key()
    idp.kid = "key-2"
    idp.jwks = {"keys": [_jwk(idp.key, idp.kid)]}
    assert _finish(sso_client, idp).headers["location"] == f"{PUBLIC_URL}/"
    assert [url for url, _, _ in idp.calls].count(f"{ISSUER}/keys") == 2


def test_discovery_and_keys_are_read_once_not_per_sign_in(sso_client, idp, user):
    for _ in range(3):
        assert _finish(sso_client, idp).headers["location"] == f"{PUBLIC_URL}/"
        sso_client.post("/auth/logout")
    urls = [url for url, _, _ in idp.calls]
    assert urls.count(f"{ISSUER}/.well-known/openid-configuration") == 1
    assert urls.count(f"{ISSUER}/keys") == 1


def test_a_discovery_document_for_another_issuer_is_refused(sso_client, idp):
    idp.metadata["issuer"] = "https://id.example.com/another"
    assert _refused(sso_client.get("/auth/sso/start", follow_redirects=False)) == "failed"


def test_a_discovery_document_with_a_plain_http_endpoint_is_refused(sso_client, idp):
    idp.metadata["token_endpoint"] = "http://id.example.com/token"
    assert _refused(sso_client.get("/auth/sso/start", follow_redirects=False)) == "failed"


def _token_call(idp):
    return next((form, headers) for url, form, headers in idp.calls if url == idp.metadata["token_endpoint"])


def test_the_client_signs_in_with_basic_auth_by_default(sso_client, idp, user):
    _finish(sso_client, idp)
    form, headers = _token_call(idp)
    assert "client_secret" not in form
    pair = base64.b64decode(headers["Authorization"].removeprefix("Basic ")).decode()
    assert pair == "ferryman-client:s3cret%2Fwith%3Aodd%20chars"


def test_the_client_secret_goes_in_the_form_when_that_is_all_the_provider_takes(sso_client, idp, user):
    idp.metadata["token_endpoint_auth_methods_supported"] = ["client_secret_post"]
    _finish(sso_client, idp)
    form, headers = _token_call(idp)
    assert form["client_id"] == CLIENT_ID and form["client_secret"] == CLIENT_SECRET
    assert "Authorization" not in headers


def test_a_refusal_logs_its_reason_and_tells_the_page_only_a_code(sso_client, idp, user):
    idp.claims["email"] = "stranger@b.com"
    with patch.object(sso, "log") as log:
        response = _finish(sso_client, idp)
    assert _refused(response) == "no_account"
    assert "stranger" not in response.headers["location"]
    log.warning.assert_called_once()


def test_fetch_json_refuses_anything_but_https():
    with pytest.raises(SsoRefused) as refused:
        sso.fetch_json("http://id.example.com/.well-known/openid-configuration")
    assert refused.value.code == "failed"


def test_fetch_json_refuses_the_cloud_metadata_address():
    with pytest.raises(SsoRefused):
        sso.fetch_json("https://169.254.169.254/latest/meta-data")


def test_signing_in_by_sso_replaces_the_session_that_was_there(sso_client, idp, user, member):
    login(sso_client, member)
    assert sso_client.get("/me").json()["email"] == member.email
    _finish(sso_client, idp)
    assert sso_client.get("/me").json()["email"] == user.email


@pytest.fixture
def limited_client(sso_env, idp, monkeypatch, new_client, api_engine, fernet_key, user):
    monkeypatch.setenv("FERRYMAN_PASSWORD_SIGN_IN_EMAILS", f" {user.email.upper()} ")
    return new_client(app=create_app(engine=api_engine, session_secret="test-secret", secret_key=fernet_key))


def test_with_passwords_limited_only_the_kept_accounts_sign_in_with_one(limited_client, user, member):
    assert limited_client.get("/auth/methods").json() == {"password": "limited", "sso": "Example ID"}
    refused = limited_client.post("/auth/login", json={"email": member.email, "password": member.password})
    unknown = limited_client.post("/auth/login", json={"email": "nobody@b.com", "password": "pw"})
    # The same answer as an unknown email: it names no kept account.
    assert refused.status_code == unknown.status_code == 401
    assert refused.json() == unknown.json()
    login(limited_client, user)
    assert limited_client.get("/me").json()["email"] == user.email


def test_with_passwords_limited_everyone_still_signs_in_by_sso(limited_client, idp, member):
    idp.claims["email"] = member.email
    assert _finish(limited_client, idp).headers["location"] == f"{PUBLIC_URL}/"
    assert limited_client.get("/me").json()["email"] == member.email


def test_one_audience_with_our_own_azp_is_accepted(sso_client, idp, user):
    idp.claims["azp"] = CLIENT_ID
    assert _finish(sso_client, idp).headers["location"] == f"{PUBLIC_URL}/"


def test_a_state_that_is_not_ascii_is_refused_not_an_error(sso_client, idp, user):
    # Review of #436: compare_digest raises TypeError on a non-ASCII str, which was a 500.
    _start(sso_client, idp)
    assert _refused(_callback(sso_client, code="the-code", state="\u00e9tat")) == "failed"
    assert sso_client.get("/me").status_code == 401


def test_a_nonce_that_is_not_ascii_is_refused_not_an_error(sso_client, idp, user):
    query = _start(sso_client, idp)
    idp.claims["nonce"] = "\u00e9"
    assert _refused(_callback(sso_client, code="the-code", state=query["state"])) == "failed"


def _access_line(path: str) -> str:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("10.0.0.1:5", "GET", path, "1.1", 303),
        None,
    )
    assert sso.CallbackQueryFilter().filter(record) is True
    return record.getMessage()


def test_the_access_log_leaves_out_the_callback_s_code_and_state():
    line = _access_line("/auth/sso/callback?code=the-code&state=the-state")
    assert line == '10.0.0.1:5 - "GET /auth/sso/callback?[redacted] HTTP/1.1" 303'


def test_the_access_log_keeps_every_other_query():
    line = _access_line("/runs?status=FAILED")
    assert line == '10.0.0.1:5 - "GET /runs?status=FAILED HTTP/1.1" 303'
    assert _access_line("/auth/sso/start?next=%2Fruns").endswith('/auth/sso/start?next=%2Fruns HTTP/1.1" 303')


def _without_alg(idp) -> None:
    # As Microsoft Entra publishes its keys: no `alg` on any of them.
    idp.jwks = {"keys": [{k: v for k, v in key.items() if k != "alg"} for key in idp.jwks["keys"]]}


@pytest.mark.parametrize("algorithm", ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512"])
def test_an_rsa_key_that_names_no_algorithm_verifies_whichever_the_token_names(sso_client, idp, user, algorithm):
    _without_alg(idp)
    idp.algorithm = algorithm
    assert _finish(sso_client, idp).headers["location"] == f"{PUBLIC_URL}/"
    assert sso_client.get("/me").status_code == 200


def test_a_key_that_names_its_algorithm_is_held_to_it(sso_client, idp, user):
    idp.algorithm = "PS256"
    assert _refused(_finish(sso_client, idp)) == "failed"


@pytest.mark.parametrize(
    "tamper",
    [
        lambda idp: setattr(idp, "signing_key", _other_key()),
        lambda idp: (setattr(idp, "algorithm", "HS256"), setattr(idp, "signing_key", CLIENT_SECRET.encode() * 3)),
        lambda idp: (
            setattr(idp, "algorithm", "ES256"),
            setattr(idp, "signing_key", ec.generate_private_key(ec.SECP256R1())),
        ),
    ],
    ids=["another key", "hs256", "another kind of key"],
)
def test_an_rsa_key_that_names_no_algorithm_still_refuses_what_it_did_not_sign(sso_client, idp, user, tamper):
    _without_alg(idp)
    query = _start(sso_client, idp)
    tamper(idp)
    assert _refused(_callback(sso_client, code="the-code", state=query["state"])) == "failed"
    assert sso_client.get("/me").status_code == 401


def _reason(log) -> str:
    return str(log.warning.call_args.args[2])


def test_the_log_names_the_provider_s_error_code_and_nothing_else_it_sent(sso_client, idp, user):
    query = _start(sso_client, idp)
    with patch.object(sso, "log") as log:
        _callback(sso_client, error="unauthorized_client", error_description="secret words", state=query["state"])
    assert "(unauthorized_client)" in _reason(log) and "secret words" not in _reason(log)
    query = _start(sso_client, idp)
    with patch.object(sso, "log") as log:
        _callback(sso_client, error="made up\nby the address", state=query["state"])
    assert "made up" not in _reason(log)


@pytest.mark.parametrize(
    ("body", "named"),
    [
        (b'{"error": "invalid_grant", "error_description": "Code the-code not valid"}', "invalid_grant"),
        (b'{"error": "the-code"}', None),
        (b'{"error": ["invalid_grant"]}', None),
        (b"<html>Bad Gateway</html>", None),
        (b"[]", None),
    ],
)
def test_a_refused_request_s_error_code_is_read_only_when_it_is_one_of_the_standard_s(body, named):
    error = urllib.error.HTTPError("https://id.example.com/token", 400, "Bad Request", Message(), io.BytesIO(body))
    assert sso._error_code(error) == named


def test_a_refusal_whose_body_is_cut_short_is_still_a_refusal_by_its_status():
    class CutShort(io.BytesIO):
        def read(self, *args):
            raise http.client.IncompleteRead(b'{"error": "inv')

    error = urllib.error.HTTPError("https://id.example.com/token", 400, "Bad Request", Message(), CutShort())
    assert sso._error_code(error) is None


class _Answer(io.BytesIO):
    # What the opener hands back, read whole or cut short.
    def __init__(self, body=b"", cut=False):
        super().__init__(body)
        self.cut = cut

    def read(self, *args):
        if self.cut:
            raise http.client.IncompleteRead(b"{")
        return super().read(*args)


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (_Answer(cut=True), "could not be reached"),
        (_Answer(b"<html>"), "did not answer with JSON"),
        (_Answer(b"[" * 200_000), "did not answer with JSON"),
        (http.client.BadStatusLine("nonsense"), "could not be reached"),
        (http.client.InvalidURL("a space"), "could not be reached"),
    ],
    ids=["cut short", "not JSON", "nested too deep", "not HTTP", "no such path"],
)
def test_an_answer_that_is_no_answer_is_a_refusal(monkeypatch, answer, said):
    # Each was a 500 at the callback, with nothing on the sign-in page.
    class Opener:
        def open(self, request, timeout):
            if isinstance(answer, Exception):
                raise answer
            return answer

    monkeypatch.setattr(sso, "check_endpoint", lambda host, port: "203.0.113.1")
    monkeypatch.setattr(sso, "pinned_opener", lambda host, endpoint: Opener())
    with pytest.raises(SsoRefused, match=said):
        sso.fetch_json("https://id.example.com/token")


def test_a_url_that_cannot_be_read_is_a_refusal():
    with pytest.raises(SsoRefused, match="can't be read"):
        sso.fetch_json("https://[id.example.com/token")


@pytest.mark.parametrize("value", ["https://[half", 5, None, ["https://id.example.com"]])
def test_a_discovery_document_with_an_endpoint_that_is_no_url_is_refused(sso_client, idp, value):
    idp.metadata["token_endpoint"] = value
    r = sso_client.get("/auth/sso/start", follow_redirects=False)
    assert _refused(r) == "failed"


@pytest.mark.parametrize("methods", [5, "client_secret_basic", {}, None])
def test_a_list_of_sign_in_methods_that_is_no_list_reads_as_none(sso_client, idp, user, methods):
    idp.metadata["token_endpoint_auth_methods_supported"] = methods
    assert _finish(sso_client, idp).headers["location"] == f"{PUBLIC_URL}/"
    assert _token_call(idp)[1]["Authorization"].startswith("Basic ")


def test_a_key_whose_algorithm_is_no_name_is_a_refusal(sso_client, idp, user):
    idp.jwks["keys"][0]["alg"] = ["RS256"]
    assert _refused(_finish(sso_client, idp)) == "failed"


@pytest.mark.parametrize("token", ["\ud800.a.b", "é.a.b", "", 5])
def test_a_token_that_is_no_token_is_a_refusal(sso_client, idp, user, monkeypatch, token):
    monkeypatch.setattr(idp, "token", lambda: token)
    assert _refused(_finish(sso_client, idp)) == "failed"


@pytest.mark.parametrize(
    ("claims", "code"),
    [
        ({"nonce": "\ud800"}, "failed"),
        ({"email": "a\ud800@b.com"}, "no_account"),
        ({"email": "a\x00@b.com"}, "no_account"),
        ({"email": "a" * 400 + "@b.com"}, "no_account"),
    ],
)
def test_a_claim_the_database_cannot_be_asked_for_is_a_refusal(sso_client, idp, user, claims, code):
    idp.claims.update(claims)
    assert _refused(_finish(sso_client, idp)) == code
