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
