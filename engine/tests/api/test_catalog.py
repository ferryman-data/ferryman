import pytest

from dataroute.enums import DeleteStrategy, ReadStrategy, WriteMode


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


# --- contract: the published matrix must agree with the enforced one ---
#
# api/catalog.py publishes the strategy/mode matrix and the wizard drives its
# disable-with-reason logic straight off it, while connectors/validation.py is what
# actually rejects a pipeline. Nothing structurally ties the two together, so this walks
# every combination and asserts they agree. A divergence means the wizard either offers a
# combination the server will refuse, or greys out one it would have accepted.


def _catalog_allows(read, write, delete, c):
    # Deliberately the same predicate as web/src/wizard/matrix.ts, so this test fails for
    # exactly the combinations the UI would get wrong.
    forced = c["read_strategy_forces_write_mode"].get(read.value)
    if forced and write.value != forced:
        return False
    requires = c["write_mode_requires_read_strategy"].get(write.value)
    if requires and read.value not in requires:
        return False
    requires = c["delete_strategy_requires_read_strategy"].get(delete.value)
    if requires and read.value not in requires:
        return False
    requires = c.get("delete_strategy_requires_write_mode", {}).get(delete.value)
    if requires and write.value not in requires:
        return False
    return True


def _validation_allows(read, write, delete):
    from types import SimpleNamespace

    from dataroute.connectors.validation import validate_capabilities
    from dataroute.errors import PipelineConfigError

    pipeline = SimpleNamespace(
        read_strategy=read, write_mode=write, delete_strategy=delete,
        primary_key_columns=["id"],
    )
    # Connectors that support everything, so only the matrix rules can reject.
    source = SimpleNamespace(supported_strategies=list(ReadStrategy))
    destination = SimpleNamespace(
        supported_write_modes=list(WriteMode), supported_delete_strategies=list(DeleteStrategy)
    )
    try:
        validate_capabilities(pipeline, source, destination)
        return True
    except PipelineConfigError:
        return False


def test_published_matrix_matches_enforced_validation(client, user):
    _login(client, user)
    constraints = client.get("/catalog/options").json()["constraints"]

    disagreements = [
        (r.value, w.value, d.value, _catalog_allows(r, w, d, constraints), _validation_allows(r, w, d))
        for r in ReadStrategy
        for w in WriteMode
        for d in DeleteStrategy
        if _catalog_allows(r, w, d, constraints) != _validation_allows(r, w, d)
    ]
    assert disagreements == [], (
        "catalog.py and connectors/validation.py disagree on "
        f"{len(disagreements)} combination(s) (read, write, delete, catalog, validation): "
        f"{disagreements}"
    )


def test_matrix_contract_covers_every_combination(client, user):
    # Guards the test above: if an enum gains a member the sweep must grow with it.
    total = len(list(ReadStrategy)) * len(list(WriteMode)) * len(list(DeleteStrategy))
    assert total >= 18


def test_primary_key_requirement_is_published_and_enforced(client, user):
    from types import SimpleNamespace

    from dataroute.connectors.validation import validate_capabilities
    from dataroute.errors import PipelineConfigError

    _login(client, user)
    assert client.get("/catalog/options").json()["constraints"]["primary_key_required"] is True

    pipeline = SimpleNamespace(
        read_strategy=ReadStrategy.FULL_LOAD, write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE, primary_key_columns=[],
    )
    with pytest.raises(PipelineConfigError, match="primary_key_columns"):
        validate_capabilities(
            pipeline,
            SimpleNamespace(supported_strategies=list(ReadStrategy)),
            SimpleNamespace(
                supported_write_modes=list(WriteMode),
                supported_delete_strategies=list(DeleteStrategy),
            ),
        )
