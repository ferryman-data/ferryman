import json
import re
import urllib.error
import urllib.parse
import urllib.request

from dataroute.connectors.endpoints import CONNECT_TIMEOUT_SECONDS

AZURE = "azure"
AWS = "aws"
PROVIDERS = (AZURE, AWS)

# Public cloud only; a sovereign cloud (Azure Government, China) has its own sign-in host.
AZURE_AUTHORITY = "https://login.microsoftonline.com"
# Any service principal can get a token for Azure Resource Manager, so a test asks for one:
# it proves the secret without a database or any role assignment.
AZURE_TEST_SCOPE = "https://management.azure.com/.default"

_GUID = re.compile(r"^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
_DOMAIN = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9-]{1,63}\.)+[A-Za-z]{2,63}$")
_ACCESS_KEY_ID = re.compile(r"^[A-Z0-9]{16,128}$")
_REGION = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d{1,2}$")
_TRACE = re.compile(r"\s+Trace ID:")
_ROLE_ARN = re.compile(r"^arn:aws[a-z-]*:iam::\d{12}:role/[\w+=,.@/-]{1,512}$")

# Which non-secret settings each provider takes, and which of them the secret belongs to: a
# secret is only ever the secret of its own client or key, so changing that id needs it again.
_FIELDS = {
    AZURE: {"directory_id": True, "client_id": True},
    AWS: {"access_key_id": True, "region": True, "role_arn": False},
}
_IDENTITY = {AZURE: ("directory_id", "client_id"), AWS: ("access_key_id",)}


class CloudError(Exception):
    pass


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
        if not (_GUID.match(s["directory_id"]) or _DOMAIN.match(s["directory_id"])):
            return "directory_id must be the directory (tenant) id or its domain, such as contoso.onmicrosoft.com"
        if not _GUID.match(s["client_id"]):
            return "client_id must be the application (client) id, a GUID"
        return None
    if not _ACCESS_KEY_ID.match(s["access_key_id"]):
        return "access_key_id must be an AWS access key id, such as AKIAIOSFODNN7EXAMPLE"
    if not _REGION.match(s["region"]):
        return "region must be an AWS region, such as eu-west-1"
    if "role_arn" in s and not _ROLE_ARN.match(s["role_arn"]):
        return "role_arn must be an IAM role ARN, such as arn:aws:iam::123456789012:role/dataroute"
    return None


def identity_changed(provider: str, before: dict, after: dict) -> bool:
    return any(before.get(name) != after.get(name) for name in _IDENTITY[provider])


def sign_in_as(provider: str, settings: dict, secret: str) -> str:
    # Signs in with the credential and says as whom; raises CloudError with the cloud's reason.
    if provider == AZURE:
        azure_token(settings, secret, AZURE_TEST_SCOPE)
        return f"App {settings['client_id']} in directory {settings['directory_id']}"
    return aws_identity(settings, secret)


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def azure_token(settings: dict, secret: str, scope: str) -> str:
    # The OAuth 2.0 client credentials grant: the service principal's id and secret for a token
    # to `scope`, from the fixed Microsoft Entra host (not one anyone can point elsewhere).
    directory = urllib.parse.quote(settings["directory_id"], safe="")
    request = urllib.request.Request(
        f"{AZURE_AUTHORITY}/{directory}/oauth2/v2.0/token",
        data=urllib.parse.urlencode({
            "grant_type": "client_credentials",
            "client_id": settings["client_id"],
            "client_secret": secret,
            "scope": scope,
        }).encode(),
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    opener = urllib.request.build_opener(_NoRedirects)
    try:
        with opener.open(request, timeout=CONNECT_TIMEOUT_SECONDS) as response:
            body = json.load(response)
    except urllib.error.HTTPError as exc:
        raise CloudError(f"Microsoft Entra refused the sign-in: {_entra_reason(exc)}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise CloudError(f"Could not reach Microsoft Entra: {reason}") from exc
    token = body.get("access_token") if isinstance(body, dict) else None
    if not token:
        raise CloudError("Microsoft Entra answered without a token")
    return token


def _entra_reason(exc: urllib.error.HTTPError) -> str:
    # Its error_description leads with the AADSTS code and reason, then trace, correlation and
    # time stamps nobody needs on screen, on new lines or the same one.
    try:
        body = json.loads(exc.read(4096) or b"{}")
        description = body.get("error_description") or body.get("error")
    except (ValueError, OSError, AttributeError):
        description = None
    if not description:
        return f"HTTP {exc.code}"
    return _TRACE.split(description.splitlines()[0])[0].strip()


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
    # The key itself, or, when a role is set, short-lived credentials for that role.
    key_id = settings["access_key_id"]
    if "role_arn" not in settings:
        return key_id, secret, None
    sts = _aws_client("sts", settings, key_id, secret)
    answer = _aws_call(
        "assuming the role",
        lambda: sts.assume_role(RoleArn=settings["role_arn"], RoleSessionName="dataroute"),
    )
    creds = answer["Credentials"]
    return creds["AccessKeyId"], creds["SecretAccessKey"], creds["SessionToken"]


def aws_identity(settings: dict, secret: str) -> str:
    key_id, key_secret, token = aws_session(settings, secret)
    sts = _aws_client("sts", settings, key_id, key_secret, token)
    return _aws_call("the sign-in", sts.get_caller_identity)["Arn"]
