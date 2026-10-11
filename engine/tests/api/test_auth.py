def test_login_me_logout_flow(client, user):
    # not authenticated yet
    assert client.get("/me").status_code == 401

    # wrong password
    bad = client.post("/auth/login", json={"email": user.email, "password": "nope"})
    assert bad.status_code == 401

    # login
    ok = client.post("/auth/login", json={"email": user.email, "password": user.password})
    assert ok.status_code == 200

    # /me reflects the session
    me = client.get("/me")
    assert me.status_code == 200
    body = me.json()
    assert body["email"] == user.email
    assert body["tenant_id"] == str(user.tenant_id)

    # logout clears the session
    assert client.post("/auth/logout").status_code == 204
    assert client.get("/me").status_code == 401


def test_login_unknown_email(client, user):
    resp = client.post("/auth/login", json={"email": "nobody@x.com", "password": "pw"})
    assert resp.status_code == 401


def _login(client, email, password):
    r = client.post("/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return client.cookies.get("session")


def test_logout_revokes_a_captured_cookie(client, user):
    # M-01: sessions were stateless signed cookies, so one copied before logout kept
    # working for its whole 14-day life.
    cookie = _login(client, user.email, user.password)
    assert client.post("/auth/logout").status_code == 204
    client.cookies.set("session", cookie)
    assert client.get("/me").status_code == 401


def test_a_password_reset_ends_the_users_other_sessions(client, user, member, api_engine, fernet_key):
    from fastapi.testclient import TestClient

    from dataroute.api.app import create_app

    member_client = TestClient(
        create_app(engine=api_engine, session_secret="test-secret", secret_key=fernet_key),
        base_url="https://testserver",
    )
    _login(member_client, member.email, member.password)
    assert member_client.get("/me").status_code == 200

    _login(client, user.email, user.password)
    r = client.patch(f"/users/{member.id}", json={"password": "a-new-password"})
    assert r.status_code == 200, r.text
    assert member_client.get("/me").status_code == 401


def test_session_cookie_is_secure_and_short_lived(client, user):
    r = client.post("/auth/login", json={"email": user.email, "password": user.password})
    cookie = r.headers["set-cookie"].lower()
    assert "secure" in cookie
    assert "httponly" in cookie
    assert "max-age=43200" in cookie


def test_login_is_throttled_after_repeated_failures(client, user):
    # M-02: unlimited attempts per account.
    for _ in range(5):
        assert client.post("/auth/login", json={"email": user.email, "password": "nope"}).status_code == 401
    r = client.post("/auth/login", json={"email": user.email, "password": user.password})
    assert r.status_code == 429
    assert int(r.headers["retry-after"]) > 0


def test_a_successful_login_resets_the_failure_count(client, user):
    for _ in range(4):
        client.post("/auth/login", json={"email": user.email, "password": "nope"})
    assert client.post("/auth/login", json={"email": user.email, "password": user.password}).status_code == 200
    for _ in range(4):
        assert client.post("/auth/login", json={"email": user.email, "password": "nope"}).status_code == 401


def test_unknown_email_costs_a_password_verification(client, mocker):
    # M-02: argon2 ran only for existing accounts (~30ms vs ~1ms), so response time told
    # an attacker which emails exist.
    import dataroute.api.routes.auth as auth_routes

    spy = mocker.spy(auth_routes, "verify_password")
    r = client.post("/auth/login", json={"email": "nobody@x.com", "password": "pw"})
    assert r.status_code == 401
    assert spy.call_count == 1
