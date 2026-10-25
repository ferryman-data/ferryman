from dataroute.api import __main__ as entry


def test_the_api_believes_forwarded_addresses_only_from_the_trusted_proxies(monkeypatch):
    calls = {}
    monkeypatch.setenv("DATAROUTE_TRUSTED_PROXIES", "10.211.88.10")
    monkeypatch.setattr(entry, "OpsServer", lambda port: type("Ops", (), {"start": lambda self: None})())
    monkeypatch.setattr(entry, "create_app", lambda: "app")
    monkeypatch.setattr(entry.uvicorn, "run", lambda app, **kw: calls.update(app=app, **kw))
    entry.main()
    assert calls["app"] == "app"
    assert calls["forwarded_allow_ips"] == ["10.211.88.10/32"]
