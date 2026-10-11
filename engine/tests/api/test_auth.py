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
