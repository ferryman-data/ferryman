import pytest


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


def test_sign_in_ignores_the_email_s_case_and_surrounding_spaces(client, user):
    _login(client, " A@B.COM ", user.password)
    assert client.get("/me").json()["email"] == user.email


def test_logout_revokes_a_captured_cookie(client, user):
    # M-01: sessions were stateless signed cookies, so one copied before logout kept
    # working for its whole 14-day life.
    cookie = _login(client, user.email, user.password)
    assert client.post("/auth/logout").status_code == 204
    client.cookies.set("session", cookie)
    assert client.get("/me").status_code == 401


def test_a_password_reset_ends_the_users_other_sessions(client, user, member, new_client):
    member_client = new_client()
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


def test_sign_in_refuses_an_email_or_password_longer_than_one_could_be(client, user):
    # Neither can match an account, and the limit kept each email whole as a key (#268).
    long_email = client.post("/auth/login", json={"email": "a" * 400 + "@x.com", "password": "pw"})
    long_password = client.post("/auth/login", json={"email": user.email, "password": "p" * 1025})
    assert (long_email.status_code, long_password.status_code) == (422, 422)
    assert client.app.state.login_throttle._failures == {}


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
    import ferryman.api.auth as auth_svc

    spy = mocker.spy(auth_svc, "verify_password")
    r = client.post("/auth/login", json={"email": "nobody@x.com", "password": "pw"})
    assert r.status_code == 401
    assert spy.call_count == 1


# UX-35: the sidebar had no tenant indicator, and the SPA only knew the tenant's id.
def test_me_and_login_name_the_tenant(client, user):
    ok = client.post("/auth/login", json={"email": user.email, "password": user.password})
    assert ok.json()["tenant_name"] == "acme"
    assert client.get("/me").json()["tenant_name"] == "acme"
    # The version the deployment runs, for the SPA's sidebar: the package's, never a literal.
    from ferryman import VERSION

    assert ok.json()["version"] == client.get("/me").json()["version"] == VERSION


def test_logout_without_a_session_is_a_204_not_a_401(client):
    # The SPA treats any 401 (except login's) as a session lost mid-use and shows "Your
    # session ended". Signing out with an expired or missing session must not trigger that.
    assert client.post("/auth/logout").status_code == 204


def _change(client, current, new):
    return client.put("/me/password", json={"current_password": current, "new_password": new})


def test_a_user_changes_their_own_password_and_is_signed_out_everywhere(client, member, new_client):
    # This session too: keeping it would mean a new cookie while other requests still carry the
    # old one, and a late answer to one of them could put the old cookie back.
    other = new_client()
    _login(other, member.email, member.password)
    _login(client, member.email, member.password)

    r = _change(client, member.password, "a-new-password")
    assert r.status_code == 204
    assert "session=null" in r.headers["set-cookie"]
    assert client.get("/me").status_code == 401
    assert other.get("/me").status_code == 401

    fresh = new_client()
    assert fresh.post("/auth/login", json={"email": member.email, "password": member.password}).status_code == 401
    _login(fresh, member.email, "a-new-password")


def test_changing_your_password_needs_the_current_one_and_counts_toward_the_sign_in_limit(client, member):
    _login(client, member.email, member.password)
    for _ in range(5):
        r = _change(client, "wrong", "a-new-password")
        assert (r.status_code, r.json()["detail"]) == (400, "Your current password is incorrect")
    assert _change(client, member.password, "a-new-password").status_code == 429
    client.post("/auth/logout")
    assert client.post("/auth/login", json={"email": member.email, "password": member.password}).status_code == 429


def test_a_new_password_must_be_usable(client, member):
    _login(client, member.email, member.password)
    assert _change(client, member.password, "short").status_code == 422


def test_changing_your_password_needs_a_session(client):
    assert _change(client, "pw", "a-new-password").status_code == 401


def test_a_password_change_is_audited_by_field_name_only(client, user):
    _login(client, user.email, user.password)
    assert _change(client, user.password, "a-new-password").status_code == 204
    _login(client, user.email, "a-new-password")
    [event] = [e for e in client.get("/audit").json()["items"] if e["action"] == "user.update"]
    assert (event["target_name"], event["detail"]) == (user.email, {"fields": ["password"]})
    assert "a-new-password" not in client.get("/audit").text


def test_a_password_change_that_an_admin_reset_overtook_writes_nothing(client, member, api_engine, mocker, new_client):
    # The reset lands between the check of the current password and the write: the write must
    # not put back a password chosen by someone who only knew the old one.
    import sqlalchemy as sa
    from sqlalchemy.orm import Session

    import ferryman.api.auth as auth_svc
    from ferryman.api.security import hash_password
    from ferryman.db.models.user import User

    _login(client, member.email, member.password)
    checked = auth_svc.verify_password

    def reset_meanwhile(stored, given):
        ok = checked(stored, given)
        with Session(api_engine) as s:
            s.execute(
                sa.update(User)
                .where(User.id == member.id)
                .values(password_hash=hash_password("set-by-admin"), session_version=User.session_version + 1)
            )
            s.commit()
        return ok

    mocker.patch.object(auth_svc, "verify_password", side_effect=reset_meanwhile)
    r = _change(client, member.password, "a-new-password")
    assert (r.status_code, r.json()["detail"]) == (409, "Your password was changed meanwhile; sign in again")
    mocker.stopall()
    assert client.get("/me").status_code == 401
    _login(new_client(), member.email, "set-by-admin")


def _login_body(client, who) -> dict:
    r = client.post("/auth/login", json={"email": who.email, "password": who.password})
    assert r.status_code == 200
    return r.json()


def test_a_theme_is_none_until_the_account_chooses_one(client, member):
    # Null, not SYSTEM: the SPA offers up its browser's own choice only to an account with none.
    assert _login_body(client, member)["theme"] is None
    assert client.get("/me").json()["theme"] is None


def test_a_chosen_theme_follows_the_account_to_another_browser(client, member, new_client):
    # #524: the choice lived in one browser's storage.
    _login_body(client, member)
    r = client.patch("/me", json={"theme": "LIGHT"})
    assert (r.status_code, r.json()["theme"], r.json()["email"]) == (200, "LIGHT", member.email)

    other = new_client()
    assert _login_body(other, member)["theme"] == "LIGHT"
    assert other.patch("/me", json={"theme": "SYSTEM"}).json()["theme"] == "SYSTEM"
    assert client.get("/me").json()["theme"] == "SYSTEM"


def test_a_browsers_own_choice_is_taken_only_by_an_account_with_none(client, member, new_client):
    # Review of #538: two browsers read an account with no theme; one chose, and the other's
    # offer of what it held replaced that choice.
    _login_body(client, member)
    r = client.patch("/me", json={"theme": "LIGHT", "if_unset": True})
    assert (r.status_code, r.json()["theme"]) == (200, "LIGHT")

    other = new_client()
    _login_body(other, member)
    r = other.patch("/me", json={"theme": "DARK", "if_unset": True})
    assert (r.status_code, r.json()["theme"]) == (200, "LIGHT")
    assert other.patch("/me", json={"theme": "DARK"}).json()["theme"] == "DARK"


def test_a_theme_meant_for_another_account_is_refused(client, user, member):
    # Review of #538: a page signed in as one account, its save sent after another tab signed
    # the shared session in as someone else, set that account's theme.
    _login_body(client, member)
    r = client.patch("/me", json={"theme": "LIGHT", "account_id": str(user.id)})
    assert r.status_code == 409
    assert client.get("/me").json()["theme"] is None
    r = client.patch("/me", json={"theme": "LIGHT", "account_id": str(member.id)})
    assert (r.status_code, r.json()["theme"]) == (200, "LIGHT")


def test_a_theme_is_the_accounts_own(client, user, member, new_client):
    _login_body(client, member)
    client.patch("/me", json={"theme": "DARK"})
    other = new_client()
    assert _login_body(other, user)["theme"] is None


@pytest.mark.parametrize("body", [{"theme": "chartreuse"}, {"theme": "light"}, {"theme": None}, {}])
def test_only_a_known_theme_is_taken(client, member, body):
    _login_body(client, member)
    assert client.patch("/me", json=body).status_code == 422
    assert client.get("/me").json()["theme"] is None


def test_a_theme_change_needs_a_session(client):
    assert client.patch("/me", json={"theme": "LIGHT"}).status_code == 401


def test_a_background_is_none_until_the_account_chooses_one(client, member):
    assert _login_body(client, member)["background"] is None
    assert client.get("/me").json()["background"] is None


def test_a_chosen_background_follows_the_account_and_leaves_its_theme(client, user, member, new_client):
    _login_body(client, member)
    client.patch("/me", json={"theme": "LIGHT"})
    r = client.patch("/me", json={"background": "BEAMS"})
    assert (r.status_code, r.json()["background"], r.json()["theme"]) == (200, "BEAMS", "LIGHT")

    other = new_client()
    assert _login_body(other, member)["background"] == "BEAMS"
    # A theme alone leaves the background, and both can go in one request.
    assert other.patch("/me", json={"theme": "DARK"}).json()["background"] == "BEAMS"
    assert other.patch("/me", json={"background": "WAVES"}).json()["background"] == "WAVES"
    r = other.patch("/me", json={"theme": "SYSTEM", "background": "STILL"})
    assert (r.json()["theme"], r.json()["background"]) == ("SYSTEM", "STILL")
    # The account's own: another account still has none.
    assert _login_body(new_client(), user)["background"] is None


def test_a_theme_and_a_background_sent_together_are_kept_together(client, member, monkeypatch):
    # Review of #658: each was committed on its own, so a failure after the first left half a
    # request kept.
    from sqlalchemy.orm import Session

    _login_body(client, member)
    commits = []
    commit = Session.commit
    monkeypatch.setattr(Session, "commit", lambda self: (commits.append(1), commit(self))[1])
    r = client.patch("/me", json={"theme": "DARK", "background": "BUBBLES", "if_unset": True})
    assert (r.json()["theme"], r.json()["background"]) == ("DARK", "BUBBLES")
    assert len(commits) == 1


def test_a_background_meant_for_another_account_is_refused(client, user, member):
    _login_body(client, member)
    r = client.patch("/me", json={"background": "BUBBLES", "account_id": str(user.id)})
    assert r.status_code == 409
    assert client.get("/me").json()["background"] is None


@pytest.mark.parametrize(
    "body",
    [
        {"background": "mist"},
        # The first background's name until it became WAVES (migration 0064).
        {"background": "CURRENT"},
        {"background": "beams"},
        {"background": None},
        # if_unset offers up a browser's theme; a background has no such offer.
        {"background": "BEAMS", "if_unset": True},
    ],
)
def test_only_a_known_background_is_taken(client, member, body):
    _login_body(client, member)
    assert client.patch("/me", json=body).status_code == 422
    assert client.get("/me").json()["background"] is None


def test_a_nul_in_an_email_is_refused_not_a_500(client, user):
    r = client.post("/auth/login", json={"email": "a\x00@b.com", "password": "x"})
    assert r.status_code == 422
    assert "NUL" in r.text


def test_a_sign_in_the_database_did_not_answer_is_no_failed_attempt(client, user, mocker):
    # A short outage locked out, for 15 minutes, everyone who tried to sign in during it.
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session

    down = mocker.patch.object(Session, "scalar", side_effect=OperationalError("SELECT", {}, Exception("down")))
    body = {"email": user.email, "password": user.password}
    for _ in range(6):
        with pytest.raises(OperationalError):
            client.post("/auth/login", json=body)
    mocker.stop(down)
    assert client.post("/auth/login", json=body).status_code == 200


def test_an_outage_gives_back_only_its_own_attempt(client, user, mocker):
    from sqlalchemy.orm import Session

    for _ in range(4):
        client.post("/auth/login", json={"email": user.email, "password": "nope"})
    down = mocker.patch.object(Session, "scalar", side_effect=ConnectionError("down"))
    with pytest.raises(ConnectionError):
        client.post("/auth/login", json={"email": user.email, "password": "nope"})
    mocker.stop(down)
    assert client.post("/auth/login", json={"email": user.email, "password": "nope"}).status_code == 401
    assert client.post("/auth/login", json={"email": user.email, "password": "nope"}).status_code == 429
