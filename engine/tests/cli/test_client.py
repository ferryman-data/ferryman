import httpx
import pytest

from ferryman.cli.client import Api, ApiError, from_env

KEY = "drk_not-a-real-key"


def _answering(handler) -> Api:
    return Api(httpx.Client(transport=httpx.MockTransport(handler), base_url="https://ferryman.test/api/"), KEY)


def test_a_key_reads_from_the_api(api):
    assert api.get("connections") == []


def test_what_the_api_refuses_is_said_in_its_words(api_as):
    api = api_as(["pipelines:view", "runs:view"])
    with pytest.raises(ApiError) as refused:
        api.get("connections")
    assert refused.value.status == 403
    assert str(refused.value) == "The API refused (403): Missing permission: connections:view"


def test_a_key_the_api_does_not_know_is_said(new_client):
    api = Api(new_client(csrf=False), KEY)
    with pytest.raises(ApiError) as refused:
        api.get("connections")
    assert refused.value.status == 401
    assert str(refused.value).startswith("The API refused FERRYMAN_API_KEY (401): ")
    assert KEY not in str(refused.value)


def test_the_key_is_sent_as_a_bearer_token_and_nothing_follows_a_redirect():
    seen = []

    def handler(request):
        seen.append((str(request.url), request.headers["authorization"]))
        return httpx.Response(307, headers={"location": "https://elsewhere.test/connections"})

    with pytest.raises(ApiError) as refused:
        _answering(handler).get("connections")
    assert seen == [("https://ferryman.test/api/connections", f"Bearer {KEY}")]
    assert refused.value.status == 307
    assert str(refused.value) == (
        "https://ferryman.test/api/ redirects (307) to https://elsewhere.test/connections; "
        "set FERRYMAN_URL to the API's own address"
    )


@pytest.mark.parametrize("answer", [{"status": "ok"}, [1, 2], "ok", None])
def test_a_list_that_is_not_one_is_not_the_api_s(answer):
    api = _answering(lambda request: httpx.Response(200, json=answer))
    with pytest.raises(ApiError, match="did not answer as the Ferryman API"):
        api.get_list("connections")


def test_an_answer_that_is_not_the_api_s_is_said():
    api = _answering(lambda request: httpx.Response(200, html="<!doctype html><title>Ferryman</title>"))
    with pytest.raises(ApiError) as refused:
        api.get("connections")
    assert str(refused.value) == (
        "https://ferryman.test/api/ did not answer as the Ferryman API. "
        "Set FERRYMAN_URL to the API's address: behind the web image it ends in /api"
    )


def test_a_refusal_that_is_not_json_is_said_by_its_status():
    api = _answering(lambda request: httpx.Response(502, text="Bad Gateway"))
    with pytest.raises(ApiError) as refused:
        api.get("connections")
    assert str(refused.value) == "The API refused (502)"


def test_a_server_that_does_not_answer_names_the_address_and_never_the_key():
    def handler(request):
        raise httpx.ConnectError("Connection refused", request=request)

    with pytest.raises(ApiError) as refused:
        _answering(handler).get("connections")
    assert refused.value.status is None
    assert str(refused.value) == "Could not reach https://ferryman.test/api/: Connection refused"
    assert KEY not in str(refused.value)


def test_a_transport_error_that_quotes_the_request_does_not_say_the_key():
    def handler(request):
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {KEY}'", request=request)

    with pytest.raises(ApiError) as refused:
        _answering(handler).get("connections")
    assert str(refused.value) == "Could not reach https://ferryman.test/api/: Illegal header value b'Bearer ***'"


@pytest.mark.parametrize("key", ["drk_abc\ndef", "drk_abc def", "drk_abc\x00", "drk_é", ""])
def test_a_key_that_could_not_be_a_header_is_refused_before_it_is_sent(key):
    # httpx refuses such a header with an error that quotes it.
    with pytest.raises(ApiError) as refused:
        from_env({"FERRYMAN_URL": "https://ferryman.test/api", "FERRYMAN_API_KEY": f"x{key}x" if key else key})
    assert str(refused.value) in ("FERRYMAN_API_KEY is not an API key", "Set FERRYMAN_API_KEY to an API key")


def test_a_validation_refusal_names_each_field():
    detail = [{"loc": ["body", "name"], "msg": "Field required", "type": "missing"}]
    api = _answering(lambda request: httpx.Response(422, json={"detail": detail}))
    with pytest.raises(ApiError) as refused:
        api.get("connections")
    assert str(refused.value) == "The API refused (422): name: Field required"


@pytest.mark.parametrize(
    "environ, said",
    [
        ({"FERRYMAN_API_KEY": KEY}, "Set FERRYMAN_URL to the API's address"),
        ({"FERRYMAN_URL": "https://ferryman.test/api"}, "Set FERRYMAN_API_KEY to an API key"),
        ({"FERRYMAN_URL": "https://ferryman.test/api", "FERRYMAN_API_KEY": " "}, "Set FERRYMAN_API_KEY to an API key"),
        (
            {"FERRYMAN_URL": "ferryman.test/api", "FERRYMAN_API_KEY": KEY},
            "FERRYMAN_URL must begin with http:// or https://",
        ),
        ({"FERRYMAN_URL": "http://host:abc", "FERRYMAN_API_KEY": KEY}, "FERRYMAN_URL is not an address"),
        ({"FERRYMAN_URL": "http://[::1", "FERRYMAN_API_KEY": KEY}, "FERRYMAN_URL is not an address"),
    ],
)
def test_the_address_and_the_key_come_from_the_environment(environ, said):
    with pytest.raises(ApiError) as refused:
        from_env(environ)
    assert str(refused.value) == said
    assert KEY not in str(refused.value)


@pytest.mark.parametrize("url", ["https://ferryman.test/api", "https://ferryman.test/api/"])
def test_a_path_is_added_to_the_address_whether_or_not_it_ends_in_a_slash(url):
    api = from_env({"FERRYMAN_URL": url, "FERRYMAN_API_KEY": KEY})
    assert str(api.url) == "https://ferryman.test/api/"


def test_a_body_is_sent_as_json_with_the_key_and_its_query():
    seen = []

    def handler(request):
        seen.append((request.method, str(request.url), request.headers["authorization"], request.content))
        return httpx.Response(200, json={"ok": True})

    api = _answering(handler)
    assert api.post("pipelines/validate", {"a": 1}) == {"ok": True}
    assert api.patch("connections/1", {"b": 2}, params={"dry_run": "true"}) == {"ok": True}
    assert seen == [
        ("POST", "https://ferryman.test/api/pipelines/validate", f"Bearer {KEY}", b'{"a":1}'),
        ("PATCH", "https://ferryman.test/api/connections/1?dry_run=true", f"Bearer {KEY}", b'{"b":2}'),
    ]


def test_a_delete_with_nothing_to_say_answers_nothing():
    seen = []

    def handler(request):
        seen.append(request.method)
        return httpx.Response(204)

    assert _answering(handler).delete("connections/1") is None
    assert seen == ["DELETE"]


def test_a_refusal_for_asking_too_often_says_how_long_to_wait():
    api = _answering(lambda request: httpx.Response(429, json={"detail": "Too many"}, headers={"Retry-After": "7"}))
    with pytest.raises(ApiError) as refused:
        api.post("connections/check", {})
    assert (refused.value.status, refused.value.retry_after) == (429, 7.0)
