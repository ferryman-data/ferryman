def _login(client, user):
    client.post("/auth/login", json={"email": user.email, "password": user.password})


def test_catalog_requires_auth(client):
    assert client.get("/catalog/connectors").status_code == 401
    assert client.get("/catalog/options").status_code == 401


def test_catalog_connectors(client, user):
    _login(client, user)
    data = client.get("/catalog/connectors").json()
    by = {(c["name"], c["role"]): c for c in data}
    assert ("postgres", "source") in by
    assert ("azuresql", "source") in by
    assert ("postgres", "destination") in by
    assert "FULL_LOAD" in by[("postgres", "source")]["supported_strategies"]
    assert "CDC" in by[("postgres", "source")]["supported_strategies"]
    assert "CDC" not in by[("azuresql", "source")]["supported_strategies"]
    assert "config_schema" in by[("postgres", "source")]
    dst = by[("postgres", "destination")]
    assert "MERGE" in dst["supported_write_modes"]
    assert "HARD_DELETE" in dst["supported_delete_strategies"]


def test_catalog_options(client, user):
    _login(client, user)
    opts = client.get("/catalog/options").json()
    rs = {o["value"] for o in opts["read_strategies"]}
    assert {"FULL_LOAD", "INCREMENTAL", "CDC"} <= rs
    assert all(o["description"] for o in opts["read_strategies"])  # tooltip copy present
    c = opts["constraints"]
    assert c["read_strategy_forces_write_mode"]["CDC"] == "MERGE"
    assert c["write_mode_requires_read_strategy"]["REPLACE"] == ["FULL_LOAD"]
    assert set(c["delete_strategy_requires_read_strategy"]["HARD_DELETE"]) == {"FULL_LOAD", "CDC"}
    assert c["primary_key_required"] is True


def test_options_include_run_statuses(client, user):
    client.post("/auth/login", json={"email": user.email, "password": user.password})
    opts = client.get("/catalog/options").json()
    values = [o["value"] for o in opts["run_statuses"]]
    # Sourced from the RunStatus enum so the SPA's filter can't drift from the engine.
    assert "SUCCEEDED" in values and "CONFIG_ERROR" in values
    assert all(o["description"] for o in opts["run_statuses"])
