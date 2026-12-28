import json
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid

from ferryman import cloud
from ferryman.connectors.endpoints import CONNECT_TIMEOUT_SECONDS, check_endpoint, pinned_opener
from ferryman.db.models.cloud_credential import CloudCredential
from ferryman.db.models.secret_store import SecretStore
from ferryman.errors import CloudError, PipelineConfigError

AZURE_KEY_VAULT = "azure_key_vault"
TYPES = (AZURE_KEY_VAULT,)
TYPE_NAMES = {AZURE_KEY_VAULT: "Azure Key Vault"}
# How a store is signed in to: the identity of the host a process runs on, or a cloud credential.
HOST = "host"
CREDENTIAL = "credential"
SIGN_INS = (HOST, CREDENTIAL)
# The cloud whose credential signs in to each type.
CLOUDS = {AZURE_KEY_VAULT: cloud.AZURE}

MAX_ALLOWED_NAMES = 100
_PREFIX = "store:"
# A secret's name as Key Vault takes one: letters, digits and hyphens, at most 127.
SECRET_NAME = re.compile(r"^[A-Za-z0-9-]{1,127}$")
# A name a store gives out: one secret's, or a prefix ending in `*`; `*` alone is every secret.
ALLOWED_NAME = re.compile(r"^(?:[A-Za-z0-9-]{1,127}|[A-Za-z0-9-]{0,126}\*)$")
# A reference as a connection's secret setting holds it: the store's id and the secret's name.
_REF = re.compile(r"^store:([0-9a-f]{32})/([A-Za-z0-9-]{1,127})$")
# A vault's name, which is all of its host but the fixed suffix: 3 to 24 letters, digits and
# hyphens, a letter first, no hyphen last or doubled.
VAULT_NAME = re.compile(r"^(?!.*--)[a-z][a-z0-9-]{1,22}[a-z0-9]$")
_GUID = re.compile(r"^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
_VAULT_HOST = "{vault}.vault.azure.net"
_API_VERSION = "2025-07-01"
_REASON_LENGTH = 300


def ref(store_id: uuid.UUID, name: str) -> str:
    return f"{_PREFIX}{store_id.hex}/{name}"


def parse(value) -> tuple[uuid.UUID, str] | None:
    # The store and secret a setting's value names, or None when it is not a reference.
    found = _REF.fullmatch(value) if isinstance(value, str) else None
    return (uuid.UUID(found.group(1)), found.group(2)) if found else None


def refs_in(config: dict) -> dict[str, tuple[uuid.UUID, str]]:
    return {key: found for key, value in config.items() if (found := parse(value)) is not None}


def check_settings(type_: str, sign_in: str, settings: dict) -> dict:
    # The settings as stored: only the type's own, trimmed, an empty optional left out.
    if type_ not in TYPES:
        raise ValueError(f"Unknown secret store type: {type_}")
    if sign_in not in SIGN_INS:
        raise ValueError(f"Unknown sign-in: {sign_in}")
    unknown = sorted(set(settings) - {"vault", "client_id"})
    if unknown:
        raise ValueError(f"Not a setting of an Azure Key Vault store: {', '.join(unknown)}")
    vault = settings.get("vault")
    vault = vault.strip().lower() if isinstance(vault, str) else ""
    if not VAULT_NAME.fullmatch(vault):
        raise ValueError(
            "vault must be the key vault's name, the first part of its address "
            "(<name>.vault.azure.net): 3 to 24 letters, digits and hyphens"
        )
    out = {"vault": vault}
    client_id = settings.get("client_id")
    client_id = client_id.strip() if isinstance(client_id, str) else client_id
    if client_id not in (None, ""):
        if sign_in != HOST:
            raise ValueError("client_id picks one of the host's identities: leave it out with a cloud credential")
        if not isinstance(client_id, str) or not _GUID.fullmatch(client_id):
            raise ValueError("client_id must be the managed identity's client id, a GUID")
        out["client_id"] = client_id
    return out


def check_allowed_names(names: list) -> list[str]:
    if len(names) > MAX_ALLOWED_NAMES:
        raise ValueError(f"A store lists at most {MAX_ALLOWED_NAMES} names")
    out = []
    for name in names:
        name = name.strip() if isinstance(name, str) else ""
        if not ALLOWED_NAME.fullmatch(name):
            raise ValueError(
                "A name a store gives out is a secret's name (letters, digits and hyphens), or a prefix ending in *"
            )
        out.append(name)
    return sorted(set(out))


def gives_out(allowed_names: list, name: str) -> bool:
    return any(name.startswith(allowed[:-1]) if allowed.endswith("*") else name == allowed for allowed in allowed_names)


def vault_host(settings: dict) -> str:
    return _VAULT_HOST.format(vault=settings["vault"])


def read_secret(store_name: str, settings: dict, token: str, name: str) -> str:
    # One secret's current value from the vault, over HTTPS to the vault's own host, the address
    # checked and pinned and no redirect followed: the token reads every secret the identity may.
    if not SECRET_NAME.fullmatch(name):
        raise PipelineConfigError(f"'{name}' is not a secret's name in the secret store '{store_name}'")
    host = vault_host(settings)
    request = urllib.request.Request(
        f"https://{host}/secrets/{urllib.parse.quote(name, safe='')}?api-version={_API_VERSION}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    opener = pinned_opener(host, check_endpoint(host, 443, https=True))
    try:
        with opener.open(request, timeout=CONNECT_TIMEOUT_SECONDS) as response:
            body = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise PipelineConfigError(f"The secret store '{store_name}' has no secret named '{name}'") from None
        raise CloudError(f"The secret store '{store_name}' refused to give '{name}': {_reason(exc)}") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", None) or type(exc).__name__
        raise CloudError(f"Could not reach the secret store '{store_name}': {reason}") from None
    value = body.get("value") if isinstance(body, dict) else None
    if not isinstance(value, str) or not value:
        raise PipelineConfigError(f"The secret '{name}' in the secret store '{store_name}' has no value")
    return value


def _reason(exc: urllib.error.HTTPError) -> str:
    # Key Vault's own code and words (which name the caller and the action, never a value), cut
    # to one line.
    try:
        error = json.loads(exc.read(4096) or b"{}").get("error") or {}
        code, message = error.get("code"), error.get("message")
    except (ValueError, OSError, AttributeError):
        code = message = None
    if not code and not message:
        return f"HTTP {exc.code}"
    words = " ".join(str(part) for part in (code, message) if part).splitlines()[0]
    return words[:_REASON_LENGTH]


def token_for(store: SecretStore, session, resolver) -> str:
    # Signs in to the store's cloud as the store says, now. `resolver` reads the cloud
    # credential's own secret (secrets.SecretResolver).
    match store.sign_in:
        case "host":
            return cloud.host_azure_token(cloud.AZURE_VAULT_SCOPE, store.settings.get("client_id"))
        case _:
            credential = session.get(CloudCredential, store.cloud_credential_id) if store.cloud_credential_id else None
            if credential is None or credential.tenant_id != store.tenant_id:
                raise PipelineConfigError(f"The secret store '{store.name}' has no cloud credential to sign in with")
            secret = resolver.resolve(credential.secret_id.hex, store.tenant_id)
            return cloud.azure_token(dict(credential.settings), secret, cloud.AZURE_VAULT_SCOPE)


class Reader:
    # Reads the secrets one connect names, signing in to each store once. Made for one
    # resolve_connection and dropped with it: neither a token nor a value outlives the connect.
    def __init__(self, session, resolver, tenant_id: uuid.UUID) -> None:
        self._session = session
        self._resolver = resolver
        self._tenant_id = tenant_id
        self._tokens: dict[uuid.UUID, str] = {}

    def read(self, store_id: uuid.UUID, name: str) -> str:
        store = self._session.get(SecretStore, store_id)
        # Another tenant's store is reported exactly like a missing one.
        if store is None or store.tenant_id != self._tenant_id:
            raise PipelineConfigError("The secret store a secret is read from no longer exists")
        # Again here, not only when the reference was saved: the list may have been cut since.
        if not gives_out(store.allowed_names, name):
            raise PipelineConfigError(f"The secret store '{store.name}' doesn't give out the secret '{name}'")
        if store_id not in self._tokens:
            self._tokens[store_id] = token_for(store, self._session, self._resolver)
        return read_secret(store.name, dict(store.settings), self._tokens[store_id], name)
