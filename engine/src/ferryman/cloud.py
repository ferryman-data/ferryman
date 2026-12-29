import base64
import http.client
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone

from ferryman.connectors.endpoints import CONNECT_TIMEOUT_SECONDS, NoRedirects
from ferryman.errors import CloudError

AZURE = "azure"
AWS = "aws"

# Public cloud only; a sovereign cloud (Azure Government, China) has its own sign-in host.
AZURE_AUTHORITY = "https://login.microsoftonline.com"
# Any service principal can get a token for Azure Resource Manager, so a test asks for one:
# it proves the secret without a database or any role assignment.
AZURE_TEST_SCOPE = "https://management.azure.com/.default"
# Microsoft Entra's audiences for Azure Database for PostgreSQL and for Azure SQL. A token for
# either signs in to any such server the principal has a role on, so it is only ever sent to
# Azure's own hosts for that service.
AZURE_POSTGRES_SCOPE = "https://ossrdbms-aad.database.windows.net/.default"
AZURE_SQL_SCOPE = "https://database.windows.net/.default"
# Azure Storage's audience: a token for it reads any storage account the principal has a data
# role on, so it only goes to an account's own blob host, built from the account's name.
AZURE_STORAGE_SCOPE = "https://storage.azure.com/.default"
# Azure Cosmos DB's: the account's own audience, as its SDK asks for, so a token reads only that
# account; and the service-wide one the SDK falls back to when Entra doesn't know the account's
# (AADSTS500011).
AZURE_COSMOS_FALLBACK_SCOPE = "https://cosmos.azure.com/.default"
# Azure Key Vault's: a token for it reads any vault the identity has a role on, so it only goes
# to a vault's own host, built from the vault's checked name (secret_stores.read_secret).
AZURE_VAULT_SCOPE = "https://vault.azure.net/.default"
# Where a host in Azure gets a token for its own identity. A virtual machine's (and a node's) is
# the instance metadata service, at a fixed link-local address; App Service and Container Apps
# name theirs in IDENTITY_ENDPOINT, with a header value that proves the caller is the app.
_IMDS = "http://169.254.169.254/metadata/identity/oauth2/token"
_IMDS_VERSION = "2018-02-01"
_APP_IDENTITY_VERSION = "2019-08-01"
_ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"

# The databases a connector can sign in to with a cloud credential (its `cloud_database`), and
# the clouds that can sign in to each.
POSTGRES = "postgres"
AZURE_SQL = "azuresql"
AZURE_BLOB = "azureblob"
AZURE_COSMOS = "azurecosmos"
S3 = "s3"
DATABASES = {
    POSTGRES: (AZURE, AWS),
    AZURE_SQL: (AZURE,),
    AZURE_BLOB: (AZURE,),
    AZURE_COSMOS: (AZURE,),
    S3: (AWS,),
}
# A token signs in on its own, so it never goes over a connection that might not be encrypted.
SSL_MODES = ("require", "verify-ca", "verify-full")

_GUID = re.compile(r"^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
_DOMAIN = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9-]{1,63}\.)+[A-Za-z]{2,63}$")
_ACCESS_KEY_ID = re.compile(r"^[A-Z0-9]{16,128}$")
# The same rule for a connection's own key (S3).
ACCESS_KEY_ID = _ACCESS_KEY_ID
_REGION = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d{1,2}$")
_TRACE = re.compile(r"\s+Trace ID:")
# Per database: the config key naming the server, Azure's own host suffix for it, and its name.
_AZURE_HOSTS = {
    POSTGRES: (
        "host",
        re.compile(r"^[A-Za-z0-9.-]+\.postgres\.database\.azure\.com$", re.IGNORECASE),
        ".postgres.database.azure.com",
        "Azure Database for PostgreSQL",
    ),
    AZURE_SQL: (
        "server",
        re.compile(r"^[A-Za-z0-9.-]+\.database\.windows\.net$", re.IGNORECASE),
        ".database.windows.net",
        "Azure SQL",
    ),
}
_AZURE_SCOPES = {POSTGRES: AZURE_POSTGRES_SCOPE, AZURE_SQL: AZURE_SQL_SCOPE, AZURE_BLOB: AZURE_STORAGE_SCOPE}
# A storage account's name, which is all of its blob host but the fixed suffix.
STORAGE_ACCOUNT = re.compile(r"^[a-z0-9]{3,24}$")
# A Cosmos DB account's name, all of its host but the fixed suffix.
COSMOS_ACCOUNT = re.compile(r"^(?=.{3,44}$)[a-z0-9][a-z0-9-]*[a-z0-9]$")
# An AWS region, which is all of an S3 host but its fixed parts.
AWS_REGION = _REGION
_RDS_REGION = re.compile(r"\.([a-z]{2}(-[a-z]+)+-\d{1,2})\.rds\.amazonaws\.com$", re.IGNORECASE)
_ROLE_ARN = re.compile(r"^arn:aws[a-z-]*:iam::\d{12}:role/[\w+=,.@/-]{1,512}$")

# Which non-secret settings each provider takes, and which of them the secret belongs to: a
# secret is only ever the secret of its own client or key, so changing that id needs it again.
_FIELDS = {
    AZURE: {"directory_id": True, "client_id": True},
    AWS: {"access_key_id": True, "region": True, "role_arn": False},
}
_IDENTITY = {AZURE: ("directory_id", "client_id"), AWS: ("access_key_id",)}


_NAMES = {AZURE: "Azure", AWS: "AWS"}


def check_settings(provider: str, settings: dict) -> dict:
    # The settings as stored: only the provider's own fields, trimmed, an empty optional left out.
    if provider not in _FIELDS:
        raise ValueError(f"Unknown cloud: {provider}")
    fields = _FIELDS[provider]
    unknown = sorted(set(settings) - set(fields))
    if unknown:
        raise ValueError(f"Not a setting of an {provider} credential: {', '.join(unknown)}")
    out = {}
    for name, required in fields.items():
        value = settings.get(name)
        value = value.strip() if isinstance(value, str) else value
        if value in (None, ""):
            if required:
                raise ValueError(f"{name} is required")
            continue
        if not isinstance(value, str):
            raise ValueError(f"{name} must be text")
        out[name] = value
    problem = _problem(provider, out)
    if problem:
        raise ValueError(problem)
    return out


def _problem(provider: str, s: dict) -> str | None:
    if provider == AZURE:
        if not (_GUID.fullmatch(s["directory_id"]) or _DOMAIN.fullmatch(s["directory_id"])):
            return "directory_id must be the directory (tenant) id or its domain, such as contoso.onmicrosoft.com"
        if not _GUID.fullmatch(s["client_id"]):
            return "client_id must be the application (client) id, a GUID"
        return None
    if not _ACCESS_KEY_ID.fullmatch(s["access_key_id"]):
        return "access_key_id must be an AWS access key id, such as AKIAIOSFODNN7EXAMPLE"
    if not _REGION.fullmatch(s["region"]):
        return "region must be an AWS region, such as eu-west-1"
    if "role_arn" in s and not _ROLE_ARN.fullmatch(s["role_arn"]):
        return "role_arn must be an IAM role ARN, such as arn:aws:iam::123456789012:role/ferryman"
    return None


def identity_changed(provider: str, before: dict, after: dict) -> bool:
    return any(before.get(name) != after.get(name) for name in _IDENTITY[provider])


def sign_in_problem(database: str | None, provider: str, config: dict) -> str | None:
    # Why a connection with this config can't sign in with a credential of this cloud, or None.
    if database is None or provider not in DATABASES.get(database, ()):
        return f"This connector can't sign in with an {_NAMES[provider]} credential"
    if database == POSTGRES and config.get("sslmode") not in SSL_MODES:
        return (
            "A cloud sign-in sends a token as the password, so the connection must be encrypted: "
            "set SSL mode to require, verify-ca or verify-full"
        )
    # Azure SQL's certificates are publicly trusted, so checking them costs nothing here.
    if database == AZURE_SQL and (
        config.get("encrypt", "yes") != "yes" or config.get("trust_server_certificate", "no") != "no"
    ):
        return (
            "A cloud sign-in sends a token, so the connection must be encrypted to a checked "
            "server: set Encrypt to yes and Trust server certificate to no"
        )
    # Always HTTPS to <account>.blob.core.windows.net, so the name is the only thing to check.
    if database == AZURE_BLOB:
        if not STORAGE_ACCOUNT.fullmatch(str(config.get("account", ""))):
            return "The account must be a storage account's name: 3 to 24 lowercase letters and digits"
        return None
    # Always HTTPS to <account>.documents.azure.com, as Blob Storage.
    if database == AZURE_COSMOS:
        if not COSMOS_ACCOUNT.fullmatch(str(config.get("account", ""))):
            return "The account must be a Cosmos DB account's name: 3 to 44 lowercase letters, digits and hyphens"
        return None
    # Always HTTPS to s3.<region>.amazonaws.com, built from a checked region.
    if database == S3:
        if not AWS_REGION.fullmatch(str(config.get("region", ""))):
            return "The region must be an AWS region, such as eu-west-1"
        return None
    if provider == AZURE:
        key, host, suffix, service = _AZURE_HOSTS[database]
        if not host.fullmatch(str(config.get(key, ""))):
            return f"An Azure credential signs in only to {service}: the {key} must end in {suffix}"
    return None


def database_token(database: str, provider: str, settings: dict, secret: str, config: dict) -> str:
    # The token a connection with this config signs in with, made now because it expires
    # (Entra's within the hour, RDS's in 15 minutes). A session already open stays open after
    # it does.
    problem = sign_in_problem(database, provider, config)
    if problem:
        raise ValueError(problem)
    if database == AZURE_COSMOS:
        return cosmos_token(settings, secret, config["account"])
    if provider == AZURE:
        return azure_token(settings, secret, _AZURE_SCOPES[database])
    return rds_token(settings, secret, config["host"], config.get("port", 5432), config["user"])


@dataclass(frozen=True)
class AwsKeys:
    # What signs a request to AWS: the credential's own key, which doesn't expire, or a role's
    # short-lived one with its session token and when it runs out.
    access_key_id: str
    secret_access_key: str
    session_token: str | None = None
    expires: datetime | None = None


def s3_keys(provider: str, settings: dict, secret: str, config: dict) -> AwsKeys:
    # The keys a connection with this config signs its S3 requests with, made now: a role's last
    # an hour. Where database_token gives a token to send, S3 has every request signed.
    problem = sign_in_problem(S3, provider, config)
    if problem:
        raise ValueError(problem)
    key_id, key_secret, token, expires = _aws_keys(settings, secret)
    return AwsKeys(key_id, key_secret, token, expires)


def rds_token(settings: dict, secret: str, host: str, port: int, user: str) -> str:
    # An RDS IAM token is a request signed for one host, port and user, made without calling AWS
    # (except to assume the role first). It must be signed for the region the database is in,
    # which an RDS endpoint names; any other host is taken to be in the credential's region.
    key_id, key_secret, token = aws_session(settings, secret)
    found = _RDS_REGION.search(host)
    region = found.group(1).lower() if found else settings["region"]
    rds = _aws_client("rds", {**settings, "region": region}, key_id, key_secret, token)
    return _aws_call(
        "the database token",
        lambda: rds.generate_db_auth_token(DBHostname=host, Port=port, DBUsername=user, Region=region),
    )


def sign_in_as(provider: str, settings: dict, secret: str) -> str:
    # Signs in with the credential and says as whom; raises CloudError with the cloud's reason.
    if provider == AZURE:
        azure_token(settings, secret, AZURE_TEST_SCOPE)
        return f"App {settings['client_id']} in directory {settings['directory_id']}"
    return aws_identity(settings, secret)


def azure_token(settings: dict, secret: str, scope: str) -> str:
    # The OAuth 2.0 client credentials grant: the service principal's id and secret for a token
    # to `scope`, from the fixed Microsoft Entra host (not one anyone can point elsewhere).
    return _entra_token(
        settings["directory_id"],
        {
            "grant_type": "client_credentials",
            "client_id": settings["client_id"],
            "client_secret": secret,
            "scope": scope,
        },
    )


def _entra_token(directory_id: str, form: dict) -> str:
    directory = urllib.parse.quote(directory_id, safe="")
    request = urllib.request.Request(
        f"{AZURE_AUTHORITY}/{directory}/oauth2/v2.0/token",
        data=urllib.parse.urlencode(form).encode(),
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    opener = urllib.request.build_opener(NoRedirects)
    try:
        with opener.open(request, timeout=CONNECT_TIMEOUT_SECONDS) as response:
            body = json.load(response)
    except urllib.error.HTTPError as exc:
        raise CloudError(f"Microsoft Entra refused the sign-in: {_entra_reason(exc)}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
        reason = getattr(exc, "reason", exc)
        raise CloudError(f"Could not reach Microsoft Entra: {reason}") from exc
    except ValueError as exc:
        # A proxy's own page, say. Never repeated: what was sent back could be anything.
        raise CloudError("Microsoft Entra did not answer with JSON") from exc
    token = body.get("access_token") if isinstance(body, dict) else None
    if not isinstance(token, str) or not token:
        raise CloudError("Microsoft Entra answered without a token")
    return token


def host_identity_kind(environ=None) -> str:
    # Which of Azure's three ways this process would ask for its host's identity, read from the
    # environment the platform sets: a Kubernetes workload identity, an app's identity endpoint,
    # or the instance metadata service, which is tried when neither is named.
    environ = os.environ if environ is None else environ
    if environ.get("AZURE_FEDERATED_TOKEN_FILE"):
        return "workload"
    if environ.get("IDENTITY_ENDPOINT") and environ.get("IDENTITY_HEADER"):
        return "app"
    return "imds"


def host_azure_token(scope: str, client_id: str | None = None, environ=None) -> str:
    # A token to `scope` for the identity Azure gave the host this process runs on (a managed
    # identity, or a workload identity on Kubernetes): no secret of ours signs in. `client_id`
    # picks one of several user-assigned identities. Works only where the host has one.
    environ = os.environ if environ is None else environ
    match host_identity_kind(environ):
        case "workload":
            return _workload_token(scope, client_id, environ)
        case "app":
            return _managed_token(
                environ["IDENTITY_ENDPOINT"],
                _APP_IDENTITY_VERSION,
                {"X-IDENTITY-HEADER": environ["IDENTITY_HEADER"]},
                scope,
                client_id,
            )
        case _:
            return _managed_token(_IMDS, _IMDS_VERSION, {"Metadata": "true"}, scope, client_id)


def _workload_token(scope: str, client_id: str | None, environ) -> str:
    # Microsoft Entra Workload ID: the service account token Kubernetes projects into the pod is
    # exchanged at Entra for a token of the identity federated with it. The file is read each
    # time, since Kubernetes replaces it before it expires.
    directory, client = environ.get("AZURE_TENANT_ID"), client_id or environ.get("AZURE_CLIENT_ID")
    if not directory or not client:
        raise CloudError(
            "This host's workload identity is incomplete: AZURE_FEDERATED_TOKEN_FILE is set, "
            "but AZURE_TENANT_ID or AZURE_CLIENT_ID is not"
        )
    try:
        with open(environ["AZURE_FEDERATED_TOKEN_FILE"], encoding="ascii") as file:
            assertion = file.read().strip()
    except (OSError, ValueError) as exc:
        raise CloudError(f"Could not read this host's workload identity token: {type(exc).__name__}") from None
    return _entra_token(
        directory,
        {
            "grant_type": "client_credentials",
            "client_id": client,
            "client_assertion_type": _ASSERTION_TYPE,
            "client_assertion": assertion,
            "scope": scope,
        },
    )


def _managed_token(endpoint: str, version: str, headers: dict, scope: str, client_id: str | None) -> str:
    # A managed identity's token from the host's own token service. It takes a resource, which is
    # the scope without `/.default`. Asked directly, never through a proxy and never redirected:
    # the service is on the host, and its answer is a token.
    query = {"api-version": version, "resource": scope.removesuffix("/.default")}
    if client_id:
        query["client_id"] = client_id
    request = urllib.request.Request(f"{endpoint}?{urllib.parse.urlencode(query)}", headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirects)
    try:
        with opener.open(request, timeout=CONNECT_TIMEOUT_SECONDS) as response:
            body = json.load(response)
    except urllib.error.HTTPError as exc:
        raise CloudError(f"This host's Azure identity was refused a token: {_entra_reason(exc)}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, http.client.HTTPException) as exc:
        reason = getattr(exc, "reason", exc)
        raise CloudError(
            f"This host has no Azure identity to sign in with (its token service did not answer: {reason})"
        ) from exc
    token = body.get("access_token") if isinstance(body, dict) else None
    if not isinstance(token, str) or not token:
        raise CloudError("This host's Azure identity service answered without a token")
    return token


def cosmos_token(settings: dict, secret: str, account: str) -> str:
    try:
        return azure_token(settings, secret, f"https://{account}.documents.azure.com/.default")
    except CloudError as exc:
        if "AADSTS500011" not in str(exc):
            raise
    return azure_token(settings, secret, AZURE_COSMOS_FALLBACK_SCOPE)


def token_expiry(token: str) -> datetime | None:
    # When a Microsoft Entra token expires, from its own exp claim, read without verifying it:
    # only the time is taken from it, to make the next one before it runs out. None when it
    # isn't a JWT carrying one.
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return datetime.fromtimestamp(int(claims["exp"]), timezone.utc)
    except (IndexError, ValueError, TypeError, KeyError, OverflowError):
        return None


def _entra_reason(exc: urllib.error.HTTPError) -> str:
    # Its error_description leads with the AADSTS code and reason, then trace, correlation and
    # time stamps nobody needs on screen, on new lines or the same one.
    try:
        body = json.loads(exc.read(4096) or b"{}")
        description = body.get("error_description") or body.get("error")
    except (ValueError, OSError, AttributeError, http.client.HTTPException):
        description = None
    # strip: splitlines() of white space alone has no first line to show.
    if not isinstance(description, str) or not description.strip():
        return f"HTTP {exc.code}"
    return _TRACE.split(description.strip().splitlines()[0])[0].strip()


def _aws_client(service: str, settings: dict, key_id: str, secret: str, session_token=None):
    try:
        import botocore.session
        from botocore.config import Config
    except ImportError as exc:
        raise CloudError("AWS support isn't installed: the engine needs its aws extra (botocore)") from exc
    return botocore.session.Session().create_client(
        service,
        region_name=settings["region"],
        aws_access_key_id=key_id,
        aws_secret_access_key=secret,
        aws_session_token=session_token,
        config=Config(
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
            read_timeout=CONNECT_TIMEOUT_SECONDS,
            retries={"max_attempts": 1},
        ),
    )


def _aws_call(what: str, call):
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        return call()
    except ClientError as exc:
        error = exc.response.get("Error", {})
        raise CloudError(f"AWS refused {what}: {error.get('Message') or error.get('Code')}") from exc
    except BotoCoreError as exc:
        raise CloudError(f"Could not reach AWS for {what}: {exc}") from exc


def aws_session(settings: dict, secret: str) -> tuple[str, str, str | None]:
    return _aws_keys(settings, secret)[:3]


def _aws_keys(settings: dict, secret: str) -> tuple[str, str, str | None, datetime | None]:
    # The key itself, or, when a role is set, short-lived credentials for that role and when
    # they expire.
    key_id = settings["access_key_id"]
    if "role_arn" not in settings:
        return key_id, secret, None, None
    sts = _aws_client("sts", settings, key_id, secret)
    answer = _aws_call(
        "assuming the role",
        lambda: sts.assume_role(RoleArn=settings["role_arn"], RoleSessionName="ferryman"),
    )
    creds = answer["Credentials"]
    expires = creds.get("Expiration")
    return (
        creds["AccessKeyId"],
        creds["SecretAccessKey"],
        creds["SessionToken"],
        expires if isinstance(expires, datetime) else None,
    )


def aws_identity(settings: dict, secret: str) -> str:
    key_id, key_secret, token = aws_session(settings, secret)
    sts = _aws_client("sts", settings, key_id, key_secret, token)
    return _aws_call("the sign-in", sts.get_caller_identity)["Arn"]
