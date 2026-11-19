from ferryman.api import __main__ as entry


def test_the_api_believes_forwarded_addresses_only_from_the_trusted_proxies(monkeypatch):
    calls = {}
    monkeypatch.setenv("FERRYMAN_TRUSTED_PROXIES", "10.211.88.10")
    monkeypatch.setattr(entry, "OpsServer", lambda port: type("Ops", (), {"start": lambda self: None})())
    monkeypatch.setattr(entry, "create_app", lambda: "app")
    monkeypatch.setattr(entry.uvicorn, "run", lambda app, **kw: calls.update(app=app, **kw))
    entry.main()
    assert calls["app"] == "app"
    assert calls["forwarded_allow_ips"] == ["10.211.88.10/32"]


def test_the_access_log_is_given_the_filter_that_redacts_the_sso_callback(monkeypatch):
    import logging

    from ferryman.api import sso

    monkeypatch.setattr(entry, "OpsServer", lambda port: type("Ops", (), {"start": lambda self: None})())
    monkeypatch.setattr(entry, "create_app", lambda: "app")
    monkeypatch.setattr(entry.uvicorn, "run", lambda app, **kw: None)
    access = logging.getLogger("uvicorn.access")
    monkeypatch.setattr(access, "filters", [])
    entry.main()
    assert any(isinstance(f, sso.CallbackQueryFilter) for f in access.filters)
