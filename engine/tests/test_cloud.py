import base64
import http.client
import io
import json
import sys
import urllib.error
import urllib.parse
from datetime import datetime, timezone

import pytest
from botocore.stub import Stubber

from ferryman import cloud
from ferryman.errors import CloudError

AZURE = {"directory_id": "11111111-2222-3333-4444-555555555555", "client_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}
AWS = {"access_key_id": "AKIAIOSFODNN7EXAMPLE", "region": "eu-west-1"}


class _Opener:
    def __init__(self, answer):
        self.answer = answer
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        if isinstance(self.answer, Exception):
            raise self.answer
        return io.BytesIO(json.dumps(self.answer).encode())


def _opener(monkeypatch, answer):
    opener = _Opener(answer)
    monkeypatch.setattr(cloud.urllib.request, "build_opener", lambda *handlers: opener)
    return opener


def test_azure_asks_entra_for_a_client_credentials_token(monkeypatch):
    opener = _opener(monkeypatch, {"access_token": "tok", "expires_in": 3599})
    assert cloud.azure_token(AZURE, "s3cret", "https://ossrdbms-aad.database.windows.net/.default") == "tok"
    request, timeout = opener.requests[0]
    assert request.full_url == f"https://login.microsoftonline.com/{AZURE['directory_id']}/oauth2/v2.0/token"
    assert request.get_method() == "POST"
    assert urllib.parse.parse_qs(request.data.decode()) == {
        "grant_type": ["client_credentials"],
        "client_id": [AZURE["client_id"]],
        "client_secret": ["s3cret"],
        "scope": ["https://ossrdbms-aad.database.windows.net/.default"],
    }
    assert timeout == cloud.CONNECT_TIMEOUT_SECONDS


def test_entra_s_refusal_reports_its_first_line_only(monkeypatch):
    body = json.dumps(
        {
            "error": "invalid_client",
            "error_description": "AADSTS7000215: Invalid client secret provided.\r\nTrace ID: 1\r\nCorrelation ID: 2",
        }
    ).encode()
    refusal = urllib.error.HTTPError("u", 401, "Unauthorized", {}, io.BytesIO(body))
    _opener(monkeypatch, refusal)
    with pytest.raises(CloudError) as exc:
        cloud.azure_token(AZURE, "wrong", cloud.AZURE_TEST_SCOPE)
    assert str(exc.value) == "Microsoft Entra refused the sign-in: AADSTS7000215: Invalid client secret provided."
    assert "wrong" not in str(exc.value)


def test_entra_s_trace_on_the_same_line_is_left_out(monkeypatch):
    # As Entra answered a real sign-in with an app that has no secret.
    body = json.dumps(
        {
            "error": "invalid_client",
            "error_description": "AADSTS700026: Client application has no configured keys. Trace ID: 71d4 "
            "Correlation ID: 872c Timestamp: 2026-10-26 17:10:50Z",
        }
    ).encode()
    _opener(monkeypatch, urllib.error.HTTPError("u", 401, "Unauthorized", {}, io.BytesIO(body)))
    with pytest.raises(CloudError) as exc:
        cloud.azure_token(AZURE, "wrong", cloud.AZURE_TEST_SCOPE)
    assert (
        str(exc.value)
        == "Microsoft Entra refused the sign-in: AADSTS700026: Client application has no configured keys."
    )


def test_an_unreachable_entra_says_so(monkeypatch):
    _opener(monkeypatch, urllib.error.URLError("timed out"))
    with pytest.raises(CloudError, match="Could not reach Microsoft Entra: timed out"):
        cloud.azure_token(AZURE, "s3cret", cloud.AZURE_TEST_SCOPE)


def test_an_answer_without_a_token_fails(monkeypatch):
    _opener(monkeypatch, {"token_type": "Bearer"})
    with pytest.raises(CloudError, match="without a token"):
        cloud.azure_token(AZURE, "s3cret", cloud.AZURE_TEST_SCOPE)


def test_the_azure_test_names_the_app_and_directory(monkeypatch):
    _opener(monkeypatch, {"access_token": "tok"})
    assert (
        cloud.sign_in_as("azure", AZURE, "s3cret") == f"App {AZURE['client_id']} in directory {AZURE['directory_id']}"
    )


def _stub_sts(monkeypatch, expect):
    # Every STS client the module makes is stubbed with the same expected calls, in order.
    made = []
    real = cloud._aws_client

    def stubbed(service, settings, key_id, secret, session_token=None):
        client = real(service, settings, key_id, secret, session_token)
        stubber = Stubber(client)
        for method, response, params in expect.pop(0):
            if isinstance(response, str):
                stubber.add_client_error(method, service_error_code=response, service_message="denied")
            else:
                stubber.add_response(method, response, params)
        stubber.activate()
        made.append((key_id, session_token))
        return client

    monkeypatch.setattr(cloud, "_aws_client", stubbed)
    return made


IDENTITY = {"UserId": "AIDA", "Account": "123456789012", "Arn": "arn:aws:iam::123456789012:user/ferryman"}


def test_aws_signs_in_with_the_key(monkeypatch):
    made = _stub_sts(monkeypatch, [[("get_caller_identity", IDENTITY, {})]])
    assert cloud.sign_in_as("aws", AWS, "secret") == IDENTITY["Arn"]
    assert made == [(AWS["access_key_id"], None)]


def test_aws_assumes_the_role_first_when_one_is_set(monkeypatch):
    role = "arn:aws:iam::123456789012:role/ferryman"
    assumed = {
        "Credentials": {
            "AccessKeyId": "ASIATEMPORARYKEY0001",
            "SecretAccessKey": "tmp",
            "SessionToken": "session",
            "Expiration": "2026-10-26T12:00:00Z",
        },
    }
    as_role = {**IDENTITY, "Arn": "arn:aws:sts::123456789012:assumed-role/ferryman/ferryman"}
    made = _stub_sts(
        monkeypatch,
        [
            [("assume_role", assumed, {"RoleArn": role, "RoleSessionName": "ferryman"})],
            [("get_caller_identity", as_role, {})],
        ],
    )
    assert cloud.sign_in_as("aws", {**AWS, "role_arn": role}, "secret") == as_role["Arn"]
    assert made == [(AWS["access_key_id"], None), ("ASIATEMPORARYKEY0001", "session")]


def test_aws_s_refusal_reports_its_message(monkeypatch):
    _stub_sts(monkeypatch, [[("get_caller_identity", "InvalidClientTokenId", None)]])
    with pytest.raises(CloudError, match="AWS refused the sign-in: denied"):
        cloud.sign_in_as("aws", AWS, "secret")


def test_without_botocore_aws_says_what_is_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "botocore.session", None)
    with pytest.raises(CloudError, match="aws extra"):
        cloud.aws_identity(AWS, "secret")


@pytest.mark.parametrize(
    "provider,before,after,changed",
    [
        ("azure", AZURE, {**AZURE, "client_id": "ffffffff-bbbb-cccc-dddd-eeeeeeeeeeee"}, True),
        ("azure", AZURE, AZURE, False),
        ("aws", AWS, {**AWS, "region": "us-east-1"}, False),
        ("aws", AWS, {**AWS, "access_key_id": "AKIAOTHERKEYEXAMPLE1"}, True),
    ],
)
def test_the_secret_belongs_to_its_client_or_key(provider, before, after, changed):
    assert cloud.identity_changed(provider, before, after) is changed


def test_settings_are_trimmed_and_a_govcloud_region_is_a_region():
    assert cloud.check_settings("aws", {**AWS, "region": " us-gov-west-1 "})["region"] == "us-gov-west-1"


# --- signing in to a database ---

AZURE_PG = {"host": "prod.postgres.database.azure.com", "port": 5432, "user": "ferryman-app", "sslmode": "require"}
RDS = {"host": "prod.abc123.us-east-2.rds.amazonaws.com", "port": 5432, "user": "ferryman", "sslmode": "verify-full"}


@pytest.mark.parametrize(
    "provider,config,problem",
    [
        ("azure", AZURE_PG, None),
        ("azure", {**AZURE_PG, "host": "PROD.privatelink.postgres.database.azure.com"}, None),
        (
            "azure",
            {**AZURE_PG, "host": "postgres.database.azure.com.evil.example"},
            "must end in .postgres.database.azure.com",
        ),
        ("azure", {**AZURE_PG, "host": "10.0.0.4"}, "must end in .postgres.database.azure.com"),
        ("aws", {**RDS, "host": "db.internal"}, None),
        ("aws", {**RDS, "sslmode": "prefer"}, "set SSL mode to require"),
        ("aws", {k: v for k, v in RDS.items() if k != "sslmode"}, "set SSL mode to require"),
    ],
)
def test_where_a_token_may_go(provider, config, problem):
    found = cloud.sign_in_problem(cloud.POSTGRES, provider, config)
    assert (found is None) if problem is None else (problem in found)


def test_azure_postgres_gets_a_token_for_the_postgres_audience(monkeypatch):
    opener = _opener(monkeypatch, {"access_token": "pg-token"})
    assert cloud.database_token(cloud.POSTGRES, "azure", AZURE, "s3cret", AZURE_PG) == "pg-token"
    body = urllib.parse.parse_qs(opener.requests[0][0].data.decode())
    assert body["scope"] == ["https://ossrdbms-aad.database.windows.net/.default"]


def test_a_refused_config_gets_no_token(monkeypatch):
    _opener(monkeypatch, AssertionError("no request expected"))
    with pytest.raises(ValueError, match="must end in"):
        cloud.database_token(cloud.POSTGRES, "azure", AZURE, "s3cret", {**AZURE_PG, "host": "db.example.com"})


def test_an_rds_token_is_signed_for_the_database_s_host_port_user_and_region():
    token = cloud.database_token(cloud.POSTGRES, "aws", AWS, "secret", RDS)
    host, query = token.split("/?", 1)
    assert host == "prod.abc123.us-east-2.rds.amazonaws.com:5432"
    params = urllib.parse.parse_qs(query)
    assert params["Action"] == ["connect"]
    assert params["DBUser"] == ["ferryman"]
    # The endpoint's region, not the credential's eu-west-1.
    assert "/us-east-2/rds-db/aws4_request" in params["X-Amz-Credential"][0]
    assert params["X-Amz-Credential"][0].startswith(AWS["access_key_id"])


def test_an_rds_token_for_another_host_is_signed_in_the_credential_s_region():
    token = cloud.rds_token(AWS, "secret", "db.internal", 6432, "ferryman")
    assert token.startswith("db.internal:6432/?")
    assert "/eu-west-1/rds-db/aws4_request" in urllib.parse.unquote(token)


def test_an_rds_token_with_a_role_is_signed_by_the_role_s_session(monkeypatch):
    role = "arn:aws:iam::123456789012:role/ferryman"
    assumed = {
        "Credentials": {
            "AccessKeyId": "ASIATEMPORARYKEY0001",
            "SecretAccessKey": "tmp",
            "SessionToken": "session-token",
            "Expiration": "2026-10-26T12:00:00Z",
        },
    }
    real = cloud._aws_client
    made = []

    def client(service, settings, key_id, secret, session_token=None):
        c = real(service, settings, key_id, secret, session_token)
        made.append((service, key_id))
        if service == "sts":
            stubber = Stubber(c)
            stubber.add_response("assume_role", assumed, {"RoleArn": role, "RoleSessionName": "ferryman"})
            stubber.activate()
        return c

    monkeypatch.setattr(cloud, "_aws_client", client)
    token = cloud.rds_token({**AWS, "role_arn": role}, "secret", RDS["host"], 5432, "ferryman")
    assert made == [("sts", AWS["access_key_id"]), ("rds", "ASIATEMPORARYKEY0001")]
    params = urllib.parse.parse_qs(token.split("/?", 1)[1])
    assert params["X-Amz-Security-Token"] == ["session-token"]


AZURE_SQL = {"server": "prod.database.windows.net", "database": "app"}


@pytest.mark.parametrize(
    "config,problem",
    [
        (AZURE_SQL, None),
        ({**AZURE_SQL, "server": "mi-prod.abc123.database.windows.net"}, None),
        ({**AZURE_SQL, "server": "prod.database.windows.net.evil.example"}, "must end in .database.windows.net"),
        ({**AZURE_SQL, "encrypt": "no"}, "set Encrypt to yes"),
        ({**AZURE_SQL, "trust_server_certificate": "yes"}, "Trust server certificate to no"),
    ],
)
def test_where_an_azure_sql_token_may_go(config, problem):
    found = cloud.sign_in_problem(cloud.AZURE_SQL, "azure", config)
    assert (found is None) if problem is None else (problem in found)


def test_azure_sql_takes_no_aws_credential():
    assert "can't sign in with an AWS credential" in cloud.sign_in_problem(cloud.AZURE_SQL, "aws", AZURE_SQL)


def test_azure_sql_gets_a_token_for_the_sql_audience(monkeypatch):
    opener = _opener(monkeypatch, {"access_token": "sql-token"})
    assert cloud.database_token(cloud.AZURE_SQL, "azure", AZURE, "s3cret", AZURE_SQL) == "sql-token"
    body = urllib.parse.parse_qs(opener.requests[0][0].data.decode())
    assert body["scope"] == ["https://database.windows.net/.default"]


BLOB = {"account": "contosodata", "container": "landing"}


@pytest.mark.parametrize(
    "config,problem",
    [
        (BLOB, None),
        ({**BLOB, "account": "evil.example.com/x"}, "storage account's name"),
        ({**BLOB, "account": "Contoso"}, "storage account's name"),
        ({**BLOB, "account": "contosodata\n"}, "storage account's name"),
        ({"container": "landing"}, "storage account's name"),
    ],
)
def test_a_storage_token_goes_only_to_an_accounts_own_host(config, problem):
    found = cloud.sign_in_problem(cloud.AZURE_BLOB, "azure", config)
    assert (found is None) if problem is None else (problem in found)


def test_blob_storage_takes_no_aws_credential():
    assert "can't sign in with an AWS credential" in cloud.sign_in_problem(cloud.AZURE_BLOB, "aws", BLOB)


def test_blob_storage_gets_a_token_for_the_storage_audience(monkeypatch):
    opener = _opener(monkeypatch, {"access_token": "storage-token"})
    assert cloud.database_token(cloud.AZURE_BLOB, "azure", AZURE, "s3cret", BLOB) == "storage-token"
    body = urllib.parse.parse_qs(opener.requests[0][0].data.decode())
    assert body["scope"] == ["https://storage.azure.com/.default"]


COSMOS = {"account": "contoso-orders", "database": "sales"}


@pytest.mark.parametrize(
    "config,problem",
    [
        (COSMOS, None),
        ({**COSMOS, "account": "evil.example.com/x"}, "Cosmos DB account's name"),
        ({**COSMOS, "account": "Contoso"}, "Cosmos DB account's name"),
        ({**COSMOS, "account": "-contoso"}, "Cosmos DB account's name"),
        ({**COSMOS, "account": "contoso-orders\n"}, "Cosmos DB account's name"),
        ({"database": "sales"}, "Cosmos DB account's name"),
    ],
)
def test_a_cosmos_token_goes_only_to_an_accounts_own_host(config, problem):
    found = cloud.sign_in_problem(cloud.AZURE_COSMOS, "azure", config)
    assert (found is None) if problem is None else (problem in found)


def test_cosmos_db_takes_no_aws_credential():
    assert "can't sign in with an AWS credential" in cloud.sign_in_problem(cloud.AZURE_COSMOS, "aws", COSMOS)


def test_cosmos_db_gets_a_token_for_the_accounts_own_audience(monkeypatch):
    opener = _opener(monkeypatch, {"access_token": "cosmos-token"})
    assert cloud.database_token(cloud.AZURE_COSMOS, "azure", AZURE, "s3cret", COSMOS) == "cosmos-token"
    body = urllib.parse.parse_qs(opener.requests[0][0].data.decode())
    assert body["scope"] == ["https://contoso-orders.documents.azure.com/.default"]


class _Answers:
    # Entra's answers in turn, as its SDK's fallback meets them.
    def __init__(self, *answers):
        self.answers = list(answers)
        self.scopes = []

    def open(self, request, timeout):
        self.scopes.append(urllib.parse.parse_qs(request.data.decode())["scope"][0])
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(json.dumps(answer).encode())


def _refusal(description: str) -> urllib.error.HTTPError:
    body = json.dumps({"error": "invalid_resource", "error_description": description}).encode()
    return urllib.error.HTTPError("u", 400, "Bad Request", {}, io.BytesIO(body))


def test_cosmos_db_falls_back_to_the_service_audience_when_entra_doesnt_know_the_accounts(monkeypatch):
    answers = _Answers(
        _refusal("AADSTS500011: The resource principal named https://x was not found."), {"access_token": "t"}
    )
    monkeypatch.setattr(cloud.urllib.request, "build_opener", lambda *handlers: answers)
    assert cloud.database_token(cloud.AZURE_COSMOS, "azure", AZURE, "s3cret", COSMOS) == "t"
    assert answers.scopes == [
        "https://contoso-orders.documents.azure.com/.default",
        "https://cosmos.azure.com/.default",
    ]


def test_cosmos_db_doesnt_fall_back_from_any_other_refusal(monkeypatch):
    answers = _Answers(_refusal("AADSTS7000215: Invalid client secret provided."))
    monkeypatch.setattr(cloud.urllib.request, "build_opener", lambda *handlers: answers)
    with pytest.raises(CloudError, match="AADSTS7000215"):
        cloud.database_token(cloud.AZURE_COSMOS, "azure", AZURE, "s3cret", COSMOS)
    assert len(answers.scopes) == 1


def _jwt(claims) -> str:
    def part(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'RS256'})}.{part(claims)}.signature"


def test_a_tokens_expiry_is_read_from_its_exp_claim():
    assert cloud.token_expiry(_jwt({"exp": 1_800_000_000})) == datetime(2027, 1, 15, 8, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("token", ["opaque", "a.b.c", _jwt({"iat": 1}), _jwt({"exp": "soon"}), _jwt([1])])
def test_a_token_without_a_readable_expiry_has_none(token):
    assert cloud.token_expiry(token) is None


def test_s3_takes_only_an_aws_credential_and_a_real_region():
    assert cloud.sign_in_problem(cloud.S3, "aws", {"region": "eu-west-1"}) is None
    assert "AWS region" in cloud.sign_in_problem(cloud.S3, "aws", {"region": "s3.evil.example"})
    # A pattern's $ also matches before a trailing newline, which would go into the host's name.
    assert "AWS region" in cloud.sign_in_problem(cloud.S3, "aws", {"region": "eu-west-1\n"})
    assert "can't sign in with an Azure credential" in cloud.sign_in_problem(cloud.S3, "azure", {"region": "eu-west-1"})


def test_s3_keys_are_the_credential_s_own_key_which_never_expires():
    keys = cloud.s3_keys("aws", AWS, "secret", {"region": "eu-west-1"})
    assert keys == cloud.AwsKeys(AWS["access_key_id"], "secret", None, None)


def test_s3_keys_with_a_role_are_the_role_s_and_say_when_they_expire(monkeypatch):
    role = "arn:aws:iam::123456789012:role/ferryman"
    assumed = {
        "Credentials": {
            "AccessKeyId": "ASIATEMPORARYKEY0001",
            "SecretAccessKey": "tmp",
            "SessionToken": "session",
            # As botocore hands it over from a real answer: parsed.
            "Expiration": datetime(2026, 10, 26, 12, 0, tzinfo=timezone.utc),
        },
    }
    _stub_sts(monkeypatch, [[("assume_role", assumed, {"RoleArn": role, "RoleSessionName": "ferryman"})]])
    keys = cloud.s3_keys("aws", {**AWS, "role_arn": role}, "secret", {"region": "us-east-1"})
    assert (keys.access_key_id, keys.secret_access_key, keys.session_token) == (
        "ASIATEMPORARYKEY0001",
        "tmp",
        "session",
    )
    assert keys.expires == datetime(2026, 10, 26, 12, 0, tzinfo=timezone.utc)


def test_s3_keys_are_never_made_for_a_region_that_isnt_one():
    with pytest.raises(ValueError, match="AWS region"):
        cloud.s3_keys("aws", AWS, "secret", {"region": "nope"})


# --- the host's own identity ---

VAULT = "https://vault.azure.net/.default"


def test_which_host_identity_is_asked_follows_the_environment():
    assert cloud.host_identity_kind({}) == "imds"
    assert cloud.host_identity_kind({"IDENTITY_ENDPOINT": "http://localhost:42356/msi/token"}) == "imds"
    assert cloud.host_identity_kind({"IDENTITY_ENDPOINT": "http://x", "IDENTITY_HEADER": "h"}) == "app"
    both = {"AZURE_FEDERATED_TOKEN_FILE": "/t", "IDENTITY_ENDPOINT": "http://x", "IDENTITY_HEADER": "h"}
    assert cloud.host_identity_kind(both) == "workload"


def test_a_virtual_machine_asks_the_instance_metadata_service(monkeypatch):
    opener = _opener(monkeypatch, {"access_token": "tok", "expires_on": "1"})
    assert cloud.host_azure_token(VAULT, environ={}) == "tok"
    request, timeout = opener.requests[0]
    url = urllib.parse.urlsplit(request.full_url)
    assert f"{url.scheme}://{url.netloc}{url.path}" == "http://169.254.169.254/metadata/identity/oauth2/token"
    assert urllib.parse.parse_qs(url.query) == {"api-version": ["2018-02-01"], "resource": ["https://vault.azure.net"]}
    assert request.get_header("Metadata") == "true"
    assert request.get_method() == "GET"
    assert timeout == cloud.CONNECT_TIMEOUT_SECONDS


def test_a_user_assigned_identity_is_picked_by_its_client_id(monkeypatch):
    opener = _opener(monkeypatch, {"access_token": "tok"})
    cloud.host_azure_token(VAULT, AZURE["client_id"], environ={})
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(opener.requests[0][0].full_url).query)
    assert query["client_id"] == [AZURE["client_id"]]


def test_an_app_asks_its_identity_endpoint_with_its_header(monkeypatch):
    opener = _opener(monkeypatch, {"access_token": "tok"})
    environ = {"IDENTITY_ENDPOINT": "http://localhost:42356/msi/token", "IDENTITY_HEADER": "proof"}
    assert cloud.host_azure_token(VAULT, environ=environ) == "tok"
    request, _ = opener.requests[0]
    url = urllib.parse.urlsplit(request.full_url)
    assert f"{url.scheme}://{url.netloc}{url.path}" == "http://localhost:42356/msi/token"
    assert urllib.parse.parse_qs(url.query) == {"api-version": ["2019-08-01"], "resource": ["https://vault.azure.net"]}
    assert request.get_header("X-identity-header") == "proof"


def test_the_hosts_token_service_is_asked_directly_and_never_redirected(monkeypatch):
    built = []

    class Opener:
        def open(self, request, timeout):
            return io.BytesIO(b'{"access_token": "tok"}')

    monkeypatch.setattr(cloud.urllib.request, "build_opener", lambda *handlers: built.append(handlers) or Opener())
    cloud.host_azure_token(VAULT, environ={})
    (proxy, redirects) = built[0]
    assert isinstance(proxy, urllib.request.ProxyHandler) and proxy.proxies == {}
    assert redirects is cloud.NoRedirects


def test_a_workload_identity_exchanges_the_pods_token_at_entra(monkeypatch, tmp_path):
    token_file = tmp_path / "azure-identity-token"
    token_file.write_text("projected.jwt.token\n")
    opener = _opener(monkeypatch, {"access_token": "tok"})
    environ = {
        "AZURE_FEDERATED_TOKEN_FILE": str(token_file),
        "AZURE_TENANT_ID": AZURE["directory_id"],
        "AZURE_CLIENT_ID": AZURE["client_id"],
        # Never followed: the sign-in host is fixed.
        "AZURE_AUTHORITY_HOST": "https://login.example.com/",
    }
    assert cloud.host_azure_token(VAULT, environ=environ) == "tok"
    request, _ = opener.requests[0]
    assert request.full_url == f"https://login.microsoftonline.com/{AZURE['directory_id']}/oauth2/v2.0/token"
    assert urllib.parse.parse_qs(request.data.decode()) == {
        "grant_type": ["client_credentials"],
        "client_id": [AZURE["client_id"]],
        "client_assertion_type": ["urn:ietf:params:oauth:client-assertion-type:jwt-bearer"],
        "client_assertion": ["projected.jwt.token"],
        "scope": [VAULT],
    }


def test_a_workload_identity_reads_its_token_file_every_time(monkeypatch, tmp_path):
    token_file = tmp_path / "token"
    opener = _opener(monkeypatch, {"access_token": "tok"})
    environ = {
        "AZURE_FEDERATED_TOKEN_FILE": str(token_file),
        "AZURE_TENANT_ID": "t.example.com",
        "AZURE_CLIENT_ID": "c",
    }
    for projected in ("first", "second"):
        token_file.write_text(projected)
        cloud.host_azure_token(VAULT, environ=environ)
    sent = [urllib.parse.parse_qs(r.data.decode())["client_assertion"] for r, _ in opener.requests]
    assert sent == [["first"], ["second"]]


def test_a_workload_identity_missing_its_file_or_ids_says_so(monkeypatch, tmp_path):
    _opener(monkeypatch, {"access_token": "tok"})
    with pytest.raises(CloudError, match="AZURE_TENANT_ID or AZURE_CLIENT_ID is not"):
        cloud.host_azure_token(VAULT, environ={"AZURE_FEDERATED_TOKEN_FILE": str(tmp_path / "t")})
    environ = {"AZURE_FEDERATED_TOKEN_FILE": str(tmp_path / "gone"), "AZURE_TENANT_ID": "t", "AZURE_CLIENT_ID": "c"}
    with pytest.raises(CloudError) as raised:
        cloud.host_azure_token(VAULT, environ=environ)
    assert str(raised.value) == "Could not read this host's workload identity token: FileNotFoundError"


def test_a_host_with_no_identity_says_so(monkeypatch):
    _opener(monkeypatch, urllib.error.URLError("timed out"))
    with pytest.raises(CloudError, match="This host has no Azure identity to sign in with"):
        cloud.host_azure_token(VAULT, environ={})


def test_a_refused_host_identity_says_azures_reason(monkeypatch):
    body = io.BytesIO(json.dumps({"error": "invalid_request", "error_description": "Identity not found"}).encode())
    _opener(monkeypatch, urllib.error.HTTPError("http://x", 400, "Bad Request", None, body))  # type: ignore[arg-type]
    with pytest.raises(CloudError) as raised:
        cloud.host_azure_token(VAULT, environ={})
    assert str(raised.value) == "This host's Azure identity was refused a token: Identity not found"


@pytest.mark.parametrize("token", [5, ["tok"], {"a": 1}, ""])
def test_a_token_that_is_no_text_is_no_token(monkeypatch, token):
    _opener(monkeypatch, {"access_token": token})
    with pytest.raises(CloudError, match="without a token"):
        cloud.azure_token(AZURE, "s3cret", cloud.AZURE_TEST_SCOPE)
    with pytest.raises(CloudError, match="without a token"):
        cloud.host_azure_token(cloud.AZURE_VAULT_SCOPE, environ={})


@pytest.mark.parametrize("cut", [False, True])
def test_an_answer_that_is_not_json_says_so_and_is_not_repeated(monkeypatch, cut):
    class Page(io.BytesIO):
        def read(self, *args):
            if cut:
                raise http.client.IncompleteRead(b"<html>s3cret")
            return super().read(*args)

    opener = _opener(monkeypatch, None)
    monkeypatch.setattr(opener, "open", lambda request, timeout: Page(b"<html>s3cret</html>"))
    with pytest.raises(CloudError) as refused:
        cloud.azure_token(AZURE, "s3cret", cloud.AZURE_TEST_SCOPE)
    assert "Microsoft Entra" in str(refused.value) and "s3cret" not in str(refused.value)
    with pytest.raises(CloudError, match="no Azure identity"):
        cloud.host_azure_token(cloud.AZURE_VAULT_SCOPE, environ={})


@pytest.mark.parametrize("body", [{"error_description": 5}, {"error_description": ["x"]}, {"error": {"a": 1}}, [], "x"])
def test_a_refusal_with_no_words_says_its_status(monkeypatch, body):
    _opener(monkeypatch, urllib.error.HTTPError("u", 401, "Unauthorized", {}, io.BytesIO(json.dumps(body).encode())))
    with pytest.raises(CloudError, match="refused the sign-in: HTTP 401"):
        cloud.azure_token(AZURE, "s3cret", cloud.AZURE_TEST_SCOPE)
