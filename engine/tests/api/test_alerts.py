import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from cryptography.fernet import Fernet
from sqlalchemy.orm import Session
from tests.api.conftest import login

from ferryman.db.models.alert import AlertChannel, AlertDelivery
from ferryman.db.models.audit import AuditEvent
from ferryman.db.models.secret import Secret
from ferryman.db.models.tenant import Tenant
from ferryman.errors import SendError

URL = "https://hooks.example.com/services/T1/B2/s3cret"


def _create(client, **over):
    body = {"name": "ops", "url": URL, "format": "slack", **over}
    return client.post("/alerts/channels", json=body)


def test_alert_channels_need_a_login(client):
    assert client.get("/alerts/channels").status_code == 401


def test_a_member_cannot_see_or_add_channels(client, member):
    login(client, member)
    assert client.get("/alerts/channels").status_code == 403
    assert _create(client).status_code == 403


def test_create_stores_the_url_encrypted_and_never_returns_it(client, user, api_engine, fernet_key):
    login(client, user)
    r = _create(client)
    assert r.status_code == 201
    body = r.json()
    assert body["url_host"] == "hooks.example.com"
    assert "url" not in body and "s3cret" not in r.text
    assert "s3cret" not in client.get("/alerts/channels").text
    with Session(api_engine) as s:
        channel = s.get(AlertChannel, uuid.UUID(body["id"]))
        secret = s.get(Secret, channel.url_secret_id)
        assert Fernet(fernet_key.encode()).decrypt(secret.ciphertext).decode() == URL


def test_only_https_urls_are_accepted(client, user):
    login(client, user)
    r = _create(client, url="http://hooks.example.com/x")
    assert r.status_code == 400
    assert "https://" in r.json()["detail"]


def test_a_link_local_url_is_refused(client, user):
    login(client, user)
    r = _create(client, url="https://169.254.169.254/latest")
    assert r.status_code == 400
    assert "link-local" in r.json()["detail"]


def test_an_unknown_format_is_refused(client, user):
    login(client, user)
    assert _create(client, format="teams").status_code == 422


def test_a_second_channel_with_the_same_name_is_a_409(client, user):
    login(client, user)
    assert _create(client).status_code == 201
    assert _create(client).status_code == 409


def test_update_without_a_url_keeps_the_stored_one(client, user, api_engine, fernet_key):
    login(client, user)
    cid = _create(client).json()["id"]
    r = client.patch(f"/alerts/channels/{cid}", json={"enabled": False, "format": "json"})
    assert r.status_code == 200
    assert (r.json()["enabled"], r.json()["format"]) == (False, "json")
    with Session(api_engine) as s:
        channel = s.get(AlertChannel, uuid.UUID(cid))
        assert Fernet(fernet_key.encode()).decrypt(s.get(Secret, channel.url_secret_id).ciphertext).decode() == URL


def test_a_new_url_replaces_the_old_secret(client, user, api_engine):
    login(client, user)
    cid = _create(client).json()["id"]
    with Session(api_engine) as s:
        old = s.get(AlertChannel, uuid.UUID(cid)).url_secret_id
    r = client.patch(f"/alerts/channels/{cid}", json={"url": "https://other.example.com/hook"})
    assert r.json()["url_host"] == "other.example.com"
    with Session(api_engine) as s:
        assert s.get(Secret, old) is None
        assert s.scalar(sa.select(sa.func.count()).select_from(Secret)) == 1


def test_delete_removes_the_channel_and_its_secret(client, user, api_engine):
    login(client, user)
    cid = _create(client).json()["id"]
    assert client.delete(f"/alerts/channels/{cid}").status_code == 204
    with Session(api_engine) as s:
        assert s.scalars(sa.select(AlertChannel)).all() == []
        assert s.scalars(sa.select(Secret)).all() == []


def test_another_tenant_s_channel_is_a_404(client, user, api_engine):
    login(client, user)
    cid = _create(client).json()["id"]
    with Session(api_engine) as s:
        s.execute(sa.update(AlertChannel).values(tenant_id=_other_tenant(s)))
        s.commit()
    assert client.patch(f"/alerts/channels/{cid}", json={"enabled": False}).status_code == 404
    assert client.delete(f"/alerts/channels/{cid}").status_code == 404
    assert client.post(f"/alerts/channels/{cid}/test").status_code == 404
    assert client.get("/alerts/channels").json() == []


def test_a_malformed_channel_id_is_a_422(client, user):
    # #135: parsed by hand into a 404, where every other route lets FastAPI answer 422.
    login(client, user)
    assert client.patch("/alerts/channels/nope", json={"enabled": False}).status_code == 422
    assert client.delete("/alerts/channels/nope").status_code == 422
    assert client.post("/alerts/channels/nope/test").status_code == 422


def _other_tenant(s):
    t = Tenant(id=uuid.uuid4(), name="other")
    s.add(t)
    s.flush()
    return t.id


def test_a_test_alert_is_sent_now_and_recorded(client, user, api_engine, mocker):
    post = mocker.patch("ferryman.alerts.post")
    login(client, user)
    cid = _create(client).json()["id"]
    r = client.post(f"/alerts/channels/{cid}/test")
    assert r.json() == {"ok": True, "error": None}
    post.assert_called_once_with(URL, {"text": "Ferryman: test alert for the channel ops."})
    (row,) = client.get("/alerts/deliveries").json()["items"]
    assert (row["event"], row["status"], row["channel_name"]) == ("test", "sent", "ops")


def test_a_turned_off_channel_sends_no_test_alert(client, user, mocker):
    # The SPA disables the button; the API refuses too, so a key or a script can't send one.
    post = mocker.patch("ferryman.alerts.post")
    login(client, user)
    cid = _create(client).json()["id"]
    client.patch(f"/alerts/channels/{cid}", json={"enabled": False})
    r = client.post(f"/alerts/channels/{cid}/test")
    assert r.status_code == 409
    assert r.json()["detail"] == "This channel is turned off; turn it on to send a test alert"
    post.assert_not_called()
    assert client.get("/alerts/deliveries").json()["items"] == []


def test_a_failed_test_alert_says_why(client, user, mocker):
    mocker.patch("ferryman.alerts.post", side_effect=SendError("The webhook answered HTTP 404", retry=False))
    login(client, user)
    cid = _create(client).json()["id"]
    assert client.post(f"/alerts/channels/{cid}/test").json() == {
        "ok": False,
        "error": "The webhook answered HTTP 404",
    }
    (row,) = client.get("/alerts/deliveries").json()["items"]
    assert (row["status"], row["last_error"]) == ("failed", "The webhook answered HTTP 404")


def test_deliveries_are_the_tenant_s_newest_first(client, user, api_engine):
    with Session(api_engine) as s:
        other = _other_tenant(s)
        for tenant_id, text, when in (
            (user.tenant_id, "older", datetime(2026, 10, 1, tzinfo=timezone.utc)),
            (user.tenant_id, "newer", datetime(2026, 10, 2, tzinfo=timezone.utc)),
            (other, "theirs", datetime(2026, 10, 3, tzinfo=timezone.utc)),
        ):
            s.add(
                AlertDelivery(
                    tenant_id=tenant_id,
                    channel_name="ops",
                    event="run_failed",
                    payload={"text": text},
                    status="sent",
                    attempts=1,
                    next_attempt_at=when,
                    created_at=when,
                )
            )
        s.commit()
    login(client, user)
    page = client.get("/alerts/deliveries").json()
    assert page["total"] == 2
    assert [d["text"] for d in page["items"]] == ["newer", "older"]


def test_deliveries_filter_by_status_and_count_only_what_matches(client, user, api_engine):
    # #290: finding the alerts that weren't delivered meant paging through all of them.
    when = datetime(2026, 10, 1, tzinfo=timezone.utc)
    with Session(api_engine) as s:
        for text, status in (("a", "sent"), ("b", "failed"), ("c", "pending"), ("d", "failed")):
            s.add(
                AlertDelivery(
                    tenant_id=user.tenant_id,
                    channel_name="ops",
                    event="run_failed",
                    payload={"text": text},
                    status=status,
                    attempts=1,
                    next_attempt_at=when,
                    created_at=when,
                )
            )
        s.commit()
    login(client, user)

    def got(**params):
        page = client.get("/alerts/deliveries", params=params).json()
        return sorted(d["text"] for d in page["items"]), page["total"]

    assert got() == (["a", "b", "c", "d"], 4)
    assert got(status="failed") == (["b", "d"], 2)
    assert got(status="pending") == (["c"], 1)
    assert got(status="sent") == (["a"], 1)
    assert client.get("/alerts/deliveries", params={"status": "lost"}).status_code == 422


def test_a_delivery_says_whether_its_pipeline_still_exists(client, user, api_engine):
    # #141: a deleted pipeline's delivery linked to a page that couldn't load it.
    from ferryman.db.models.connection import Connection
    from ferryman.db.models.pipeline import Pipeline
    from ferryman.enums import DeleteStrategy, PipelineStatus, ReadStrategy, ScheduleType, WriteMode

    with Session(api_engine) as s:
        sc = Connection(
            is_source=True, id=uuid.uuid4(), tenant_id=user.tenant_id, name="s", connector="postgres", config={}
        )
        dc = Connection(
            is_destination=True, id=uuid.uuid4(), tenant_id=user.tenant_id, name="d", connector="postgres", config={}
        )
        s.add_all([sc, dc])
        s.flush()
        kept = Pipeline(
            id=uuid.uuid4(),
            tenant_id=user.tenant_id,
            name="kept",
            source_config_id=sc.id,
            destination_config_id=dc.id,
            stream="orders",
            read_strategy=ReadStrategy.FULL_LOAD,
            primary_key_columns=["id"],
            write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE,
            schedule_type=ScheduleType.MANUAL,
            status=PipelineStatus.ACTIVE,
        )
        s.add(kept)
        s.flush()
        when = datetime(2026, 10, 1, tzinfo=timezone.utc)
        for pid, name in ((kept.id, "kept"), (uuid.uuid4(), "gone"), (None, None)):
            s.add(
                AlertDelivery(
                    tenant_id=user.tenant_id,
                    channel_name="ops",
                    event="run_failed",
                    payload={"text": str(name)},
                    status="sent",
                    attempts=1,
                    next_attempt_at=when,
                    created_at=when,
                    pipeline_id=pid,
                    pipeline_name=name,
                )
            )
        s.commit()
    login(client, user)
    exists = {d["text"]: d["pipeline_exists"] for d in client.get("/alerts/deliveries").json()["items"]}
    assert exists == {"kept": True, "gone": False, "None": False}


def test_channel_changes_are_audited_by_field_name(client, user, api_engine):
    login(client, user)
    cid = _create(client).json()["id"]
    client.patch(f"/alerts/channels/{cid}", json={"url": "https://other.example.com/hook"})
    client.delete(f"/alerts/channels/{cid}")
    with Session(api_engine) as s:
        events = s.execute(sa.select(AuditEvent.action, AuditEvent.detail).order_by(AuditEvent.created_at)).all()
    assert [a for a, _ in events if a.startswith("alert_channel")] == [
        "alert_channel.create",
        "alert_channel.update",
        "alert_channel.delete",
    ]
    assert dict(events)["alert_channel.update"] == {"fields": ["url"]}
    assert "other.example.com/hook" not in str(events)


def test_a_url_that_could_never_be_sent_is_refused(client, user):
    login(client, user)
    for url in ("https://exa mple.com/hook", "https://hooks.example.com:port/x"):
        r = _create(client, url=url)
        assert r.status_code == 400, url


def test_a_test_of_a_url_stored_under_another_key_says_so(client, user, api_engine):
    login(client, user)
    cid = _create(client).json()["id"]
    with Session(api_engine) as s:
        channel = s.get(AlertChannel, uuid.UUID(cid))
        s.get(Secret, channel.url_secret_id).ciphertext = Fernet(Fernet.generate_key()).encrypt(URL.encode())
        s.commit()
    r = client.post(f"/alerts/channels/{cid}/test")
    assert r.status_code == 200
    assert r.json() == {
        "ok": False,
        "error": "The stored URL can't be decrypted with any key in FERRYMAN_SECRET_KEY; change the URL",
    }


def test_a_channel_name_of_only_spaces_is_refused_and_one_with_spaces_is_trimmed(client, user):
    login(client, user)
    assert _create(client, name="   ").status_code == 422
    created = _create(client, name="  ops  ")
    assert created.status_code == 201, created.text
    assert created.json()["name"] == "ops"
    assert client.patch(f"/alerts/channels/{created.json()['id']}", json={"name": "   "}).status_code == 422
