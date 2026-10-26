import io
import json
import sys
import urllib.error
import urllib.parse

import pytest
from botocore.stub import Stubber

from dataroute import cloud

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
    body = json.dumps({
        "error": "invalid_client",
        "error_description": "AADSTS7000215: Invalid client secret provided.\r\nTrace ID: 1\r\nCorrelation ID: 2",
    }).encode()
    refusal = urllib.error.HTTPError("u", 401, "Unauthorized", {}, io.BytesIO(body))
    _opener(monkeypatch, refusal)
    with pytest.raises(cloud.CloudError) as exc:
        cloud.azure_token(AZURE, "wrong", cloud.AZURE_TEST_SCOPE)
    assert str(exc.value) == "Microsoft Entra refused the sign-in: AADSTS7000215: Invalid client secret provided."
    assert "wrong" not in str(exc.value)


def test_entra_s_trace_on_the_same_line_is_left_out(monkeypatch):
    # As Entra answered a real sign-in with an app that has no secret.
    body = json.dumps({
        "error": "invalid_client",
        "error_description": "AADSTS700026: Client application has no configured keys. Trace ID: 71d4 "
        "Correlation ID: 872c Timestamp: 2026-10-26 17:10:50Z",
    }).encode()
    _opener(monkeypatch, urllib.error.HTTPError("u", 401, "Unauthorized", {}, io.BytesIO(body)))
    with pytest.raises(cloud.CloudError) as exc:
        cloud.azure_token(AZURE, "wrong", cloud.AZURE_TEST_SCOPE)
    assert str(exc.value) == "Microsoft Entra refused the sign-in: AADSTS700026: Client application has no configured keys."


def test_an_unreachable_entra_says_so(monkeypatch):
    _opener(monkeypatch, urllib.error.URLError("timed out"))
    with pytest.raises(cloud.CloudError, match="Could not reach Microsoft Entra: timed out"):
        cloud.azure_token(AZURE, "s3cret", cloud.AZURE_TEST_SCOPE)


def test_an_answer_without_a_token_fails(monkeypatch):
    _opener(monkeypatch, {"token_type": "Bearer"})
    with pytest.raises(cloud.CloudError, match="without a token"):
        cloud.azure_token(AZURE, "s3cret", cloud.AZURE_TEST_SCOPE)


def test_the_azure_test_names_the_app_and_directory(monkeypatch):
    _opener(monkeypatch, {"access_token": "tok"})
    assert cloud.sign_in_as("azure", AZURE, "s3cret") == f"App {AZURE['client_id']} in directory {AZURE['directory_id']}"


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


IDENTITY = {"UserId": "AIDA", "Account": "123456789012", "Arn": "arn:aws:iam::123456789012:user/dataroute"}


def test_aws_signs_in_with_the_key(monkeypatch):
    made = _stub_sts(monkeypatch, [[("get_caller_identity", IDENTITY, {})]])
    assert cloud.sign_in_as("aws", AWS, "secret") == IDENTITY["Arn"]
    assert made == [(AWS["access_key_id"], None)]


def test_aws_assumes_the_role_first_when_one_is_set(monkeypatch):
    role = "arn:aws:iam::123456789012:role/dataroute"
    assumed = {
        "Credentials": {
            "AccessKeyId": "ASIATEMPORARYKEY0001", "SecretAccessKey": "tmp",
            "SessionToken": "session", "Expiration": "2026-10-26T12:00:00Z",
        },
    }
    as_role = {**IDENTITY, "Arn": "arn:aws:sts::123456789012:assumed-role/dataroute/dataroute"}
    made = _stub_sts(monkeypatch, [
        [("assume_role", assumed, {"RoleArn": role, "RoleSessionName": "dataroute"})],
        [("get_caller_identity", as_role, {})],
    ])
    assert cloud.sign_in_as("aws", {**AWS, "role_arn": role}, "secret") == as_role["Arn"]
    assert made == [(AWS["access_key_id"], None), ("ASIATEMPORARYKEY0001", "session")]


def test_aws_s_refusal_reports_its_message(monkeypatch):
    _stub_sts(monkeypatch, [[("get_caller_identity", "InvalidClientTokenId", None)]])
    with pytest.raises(cloud.CloudError, match="AWS refused the sign-in: denied"):
        cloud.sign_in_as("aws", AWS, "secret")


def test_without_botocore_aws_says_what_is_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "botocore.session", None)
    with pytest.raises(cloud.CloudError, match="aws extra"):
        cloud.aws_identity(AWS, "secret")


@pytest.mark.parametrize("provider,before,after,changed", [
    ("azure", AZURE, {**AZURE, "client_id": "ffffffff-bbbb-cccc-dddd-eeeeeeeeeeee"}, True),
    ("azure", AZURE, AZURE, False),
    ("aws", AWS, {**AWS, "region": "us-east-1"}, False),
    ("aws", AWS, {**AWS, "access_key_id": "AKIAOTHERKEYEXAMPLE1"}, True),
])
def test_the_secret_belongs_to_its_client_or_key(provider, before, after, changed):
    assert cloud.identity_changed(provider, before, after) is changed


def test_settings_are_trimmed_and_a_govcloud_region_is_a_region():
    assert cloud.check_settings("aws", {**AWS, "region": " us-gov-west-1 "})["region"] == "us-gov-west-1"
