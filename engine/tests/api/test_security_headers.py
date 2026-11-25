import pytest

_EXPECTED = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
}


@pytest.mark.parametrize(
    "method, path, status",
    [
        ("GET", "/livez", 200),
        ("GET", "/me", 401),
        ("GET", "/docs", 200),
        ("GET", "/no-such-route", 404),
    ],
)
def test_every_answer_carries_the_security_headers(client, method, path, status):
    # #302: nothing marked the API's answers against framing or content sniffing.
    r = client.request(method, path)
    assert r.status_code == status
    assert {name: r.headers.get(name) for name in _EXPECTED} == _EXPECTED


def test_a_request_the_csrf_check_refuses_carries_them_too(new_client):
    r = new_client(csrf=False).post("/auth/logout")
    assert r.status_code == 403
    assert {name: r.headers.get(name) for name in _EXPECTED} == _EXPECTED


def test_the_session_cookie_is_same_site_lax_and_http_only(client, user):
    # Checked for #302: a page framed or fetched from another site is signed out there.
    r = client.post("/auth/login", json={"email": user.email, "password": user.password})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "samesite=lax" in cookie and "httponly" in cookie and "secure" in cookie


def test_an_api_answer_gets_no_content_security_policy(client):
    # The docs pages send their own (test_docs_pages); the SPA's is the web image's to send.
    assert "content-security-policy" not in client.get("/livez").headers
