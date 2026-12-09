import html
import re
import ssl
import time
import uuid
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy.orm import Session
from tests.api.conftest import new_user
from tests.conftest import started, unavailable

from ferryman.api.app import create_app
from ferryman.api.security import hash_password
from ferryman.enums import UserRole

# Single sign-on against a real OpenID Connect provider, Keycloak in a container, over HTTPS with
# nothing of sso.py stood in for: discovery, the keys, the token endpoint and the tokens are the
# provider's own. test_sso.py's stand-in answers as sso.py expects; this one answers as it likes.

IMAGE = "keycloak/keycloak:26.0"
REALM = "ferryman"
PUBLIC_URL = "https://ferryman.example.com"
CALLBACK = f"{PUBLIC_URL}/api/auth/sso/callback"
PASSWORD = "correct horse"


def _certificate(directory) -> str:
    # A certificate for localhost that signs itself, so it is its own trust root.
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(timezone.utc)
    names = x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(ip_address("127.0.0.1"))])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=2))
        .add_extension(names, critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    (directory / "cert.pem").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    (directory / "key.pem").write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    # Keycloak runs as another user, and reads both through a read-only mount.
    directory.chmod(0o755)
    for file in directory.iterdir():
        file.chmod(0o644)
    return str(directory / "cert.pem")


class _Keycloak:
    def __init__(self, base: str, ca: str):
        self.base, self.ca = base, ca
        self.issuer = f"{base}/realms/{REALM}"
        self.trust = ssl.create_default_context(cafile=ca)
        self._http = httpx.Client(verify=self.trust, timeout=30)

    def admin(self, method: str, path: str, **kwargs) -> httpx.Response:
        token = self._http.post(
            f"{self.base}/realms/master/protocol/openid-connect/token",
            data={"grant_type": "password", "client_id": "admin-cli", "username": "admin", "password": "admin"},
        ).json()["access_token"]
        r = self._http.request(
            method, f"{self.base}/admin/realms{path}", headers={"Authorization": f"Bearer {token}"}, **kwargs
        )
        assert r.status_code < 300, f"{method} {path}: {r.status_code} {r.text}"
        return r

    def client(self, secret: str = "s3cret", **attributes: str) -> SimpleNamespace:
        client_id = f"ferryman-{uuid.uuid4().hex[:8]}"
        body = {
            "clientId": client_id,
            "secret": secret,
            "publicClient": False,
            "standardFlowEnabled": True,
            "redirectUris": [CALLBACK],
            "attributes": attributes,
        }
        self.admin("POST", f"/{REALM}/clients", json=body)
        return SimpleNamespace(id=client_id, secret=secret)

    def person(self, *, verified: bool = True) -> str:
        email = f"{uuid.uuid4().hex[:10]}@b.com"
        body = {
            "username": email,
            "email": email,
            "emailVerified": verified,
            "enabled": True,
            "firstName": "A",
            "lastName": "B",
            "credentials": [{"type": "password", "value": PASSWORD, "temporary": False}],
        }
        self.admin("POST", f"/{REALM}/users", json=body)
        return email

    def rotate_keys(self) -> None:
        # A new signing key ahead of the realm's first, as a provider's rotation brings one in.
        body = {
            "name": f"rotated-{uuid.uuid4().hex[:8]}",
            "providerId": "rsa-generated",
            "providerType": "org.keycloak.keys.KeyProvider",
            "config": {"priority": ["200"], "algorithm": ["RS256"], "keySize": ["2048"]},
        }
        self.admin("POST", f"/{REALM}/components", json=body)

    def sign_in(self, authorize_url: str, email: str, password: str = PASSWORD) -> dict:
        # What the person's browser does at the provider: the sign-in page, its form, and the
        # redirect back to Ferryman, whose query is returned.
        with httpx.Client(verify=self.trust, timeout=30) as browser:
            page = browser.get(authorize_url)
            assert page.status_code == 200, page.text
            action = re.search(r'<form[^>]*action="([^"]+)"', page.text)
            assert action, page.text
            answer = browser.post(html.unescape(action.group(1)), data={"username": email, "password": password})
        assert answer.status_code == 302, answer.text
        location = answer.headers["location"]
        assert location.startswith(CALLBACK + "?")
        return {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}


@pytest.fixture(scope="session")
def keycloak(tmp_path_factory):
    try:
        from testcontainers.core.container import DockerContainer
    except ImportError:
        unavailable("DOCKER", "testcontainers not installed")
    directory = tmp_path_factory.mktemp("keycloak")
    ca = _certificate(directory)
    try:
        container = (
            DockerContainer(IMAGE)
            .with_env("KC_BOOTSTRAP_ADMIN_USERNAME", "admin")
            .with_env("KC_BOOTSTRAP_ADMIN_PASSWORD", "admin")
            .with_volume_mapping(str(directory), "/certs", "ro")
            .with_exposed_ports(8443)
            .with_command(
                "start-dev --https-certificate-file=/certs/cert.pem --https-certificate-key-file=/certs/key.pem "
                "--hostname-strict=false"
            )
        )
        started(container)
    except Exception as exc:
        unavailable("DOCKER", f"Keycloak container unavailable (is Docker running?): {exc}", broken=True)
    try:
        # By name, never an address: the issuer is the URL the provider is asked at.
        server = _Keycloak(f"https://localhost:{container.get_exposed_port(8443)}", ca)
        _wait_until_up(server)
        server.admin("POST", "", json={"realm": REALM, "enabled": True})
        yield server
    finally:
        container.stop()


def _wait_until_up(server: _Keycloak) -> None:
    deadline = time.monotonic() + 180
    while True:
        try:
            if httpx.get(f"{server.base}/realms/master", verify=server.trust, timeout=5).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        if time.monotonic() > deadline:
            unavailable("DOCKER", "Keycloak did not start within 3 minutes", broken=True)
        time.sleep(2)


@pytest.fixture
def signs_in(keycloak, monkeypatch, new_client, api_engine, fernet_key, tenant):
    # Ferryman set up for one of the provider's clients, and a sign-in through it from the
    # start route to the callback: the callback's answer, and the client it was made with.
    monkeypatch.setenv("SSL_CERT_FILE", keycloak.ca)
    monkeypatch.setenv("FERRYMAN_PUBLIC_URL", PUBLIC_URL)

    def app_for(registered, secret=None):
        monkeypatch.setenv("FERRYMAN_OIDC_ISSUER", keycloak.issuer)
        monkeypatch.setenv("FERRYMAN_OIDC_CLIENT_ID", registered.id)
        monkeypatch.setenv("FERRYMAN_OIDC_CLIENT_SECRET", secret or registered.secret)
        return new_client(app=create_app(engine=api_engine, session_secret="test-secret", secret_key=fernet_key))

    def go(email, *, registered=None, secret=None, client=None):
        client = client or app_for(registered or keycloak.client(), secret)
        start = client.get("/auth/sso/start", follow_redirects=False)
        assert start.status_code == 303, start.text
        assert start.headers["location"].startswith(keycloak.issuer + "/"), start.headers["location"]
        answer = keycloak.sign_in(start.headers["location"], email)
        return client.get("/auth/sso/callback", params=answer, follow_redirects=False), client

    return go


def _member(api_engine, tenant, email: str) -> None:
    with Session(api_engine) as s:
        new_user(s, tenant_id=tenant.id, email=email, password_hash=hash_password("pw"), role=UserRole.MEMBER)
        s.commit()


def _refusal(response) -> str | None:
    assert response.status_code == 303
    return parse_qs(urlsplit(response.headers["location"]).query).get("sso_error", [None])[0]


def test_a_person_the_provider_signs_in_is_signed_in_to_ferryman(keycloak, signs_in, api_engine, tenant):
    email = keycloak.person()
    _member(api_engine, tenant, email)
    answer, client = signs_in(email)
    assert _refusal(answer) is None and answer.headers["location"] == f"{PUBLIC_URL}/"
    assert client.get("/me").json()["email"] == email


@pytest.mark.parametrize("algorithm", ["RS512", "PS256", "ES256", "ES384", "EdDSA"])
def test_a_token_signed_as_the_client_is_registered_for_is_accepted(keycloak, signs_in, api_engine, tenant, algorithm):
    email = keycloak.person()
    _member(api_engine, tenant, email)
    registered = keycloak.client(**{"id.token.signed.response.alg": algorithm})
    answer, client = signs_in(email, registered=registered)
    assert _refusal(answer) is None
    assert client.get("/me").json()["email"] == email


@pytest.mark.parametrize("secret", ["with:colon/slash+plus", "sp ace&amp=eq%25", "ünïcode-ß"])
def test_a_client_secret_with_characters_basic_auth_encodes_signs_in(keycloak, signs_in, api_engine, tenant, secret):
    email = keycloak.person()
    _member(api_engine, tenant, email)
    answer, _ = signs_in(email, registered=keycloak.client(secret=secret))
    assert _refusal(answer) is None


def test_a_key_the_provider_rotates_in_between_sign_ins_is_found(keycloak, signs_in, api_engine, tenant):
    email = keycloak.person()
    _member(api_engine, tenant, email)
    answer, client = signs_in(email)
    assert _refusal(answer) is None
    keycloak.rotate_keys()
    client.post("/auth/logout")
    answer, client = signs_in(email, client=client)
    assert _refusal(answer) is None
    assert client.get("/me").json()["email"] == email


def test_an_email_the_provider_has_not_verified_signs_nobody_in(keycloak, signs_in, api_engine, tenant):
    email = keycloak.person(verified=False)
    _member(api_engine, tenant, email)
    answer, client = signs_in(email)
    assert _refusal(answer) == "unverified"
    assert client.get("/me").status_code == 401


def test_a_person_with_no_account_in_ferryman_is_refused(keycloak, signs_in):
    answer, client = signs_in(keycloak.person())
    assert _refusal(answer) == "no_account"
    assert client.get("/me").status_code == 401


def test_a_wrong_client_secret_fails_the_sign_in_and_the_log_says_why(keycloak, signs_in, api_engine, tenant, mocker):
    from ferryman.api import sso

    log = mocker.patch.object(sso, "log")
    email = keycloak.person()
    _member(api_engine, tenant, email)
    answer, client = signs_in(email, secret="not-the-secret")
    assert _refusal(answer) == "failed"
    assert client.get("/me").status_code == 401
    reason = str(log.warning.call_args.args[2])
    assert "HTTP 401 (unauthorized_client)" in reason and "not-the-secret" not in reason
