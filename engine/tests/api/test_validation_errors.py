def _login(client, user):
    client.post("/auth/login", json={"email": user.email, "password": user.password})


def test_a_validation_error_does_not_echo_the_request(client, user):
    # L-12: FastAPI's default 422 returns each error's `input`, so a malformed connection
    # create sent the plaintext password back (into proxy and APM logs).
    _login(client, user)
    r = client.post("/connections", json={
        "name": ["not a string"], "roles": ["source"], "connector": "postgres",
        "config": {"host": "h", "password": "PLAINTEXT-SECRET"},
    })
    assert r.status_code == 422
    assert "PLAINTEXT-SECRET" not in r.text
    assert "not a string" not in r.text
    assert r.json()["detail"][0]["loc"] == ["body", "name"]
    assert r.json()["detail"][0]["msg"]


def test_a_password_that_is_too_short_is_not_echoed(client, user):
    _login(client, user)
    r = client.post("/users", json={"email": "a@b.co", "password": "tiny-pw"})
    assert r.status_code == 422
    assert "tiny-pw" not in r.text
