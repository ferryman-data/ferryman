import json
import uuid
from datetime import datetime
from pathlib import Path

import psycopg2
import psycopg2.errors
import pytest
from alembic import command
from alembic.config import Config


def _cols(config, table):
    conn = psycopg2.connect(**config)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = %s",
            (table,),
        )
        cols = {r[0] for r in cur.fetchall()}
    conn.close()
    return cols


def _tables(config):
    conn = psycopg2.connect(**config)
    with conn.cursor() as cur:
        cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")
        tables = {r[0] for r in cur.fetchall()}
    conn.close()
    return tables


def test_migrations_apply_to_real_postgres(pg_config, monkeypatch):
    url = (
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    monkeypatch.setenv("FERRYMAN_DB_URL", url)

    engine_dir = Path(__file__).resolve().parents[1].parent
    cfg = Config(str(engine_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(engine_dir / "alembic"))

    command.upgrade(cfg, "head")

    assert {
        "tenants",
        "connections",
        "pipelines",
        "pipeline_runs",
        "run_claims",
    } <= _tables(pg_config)
    assert not {"source_configs", "destination_configs"} & _tables(pg_config)
    # Both migrations applied (0002 adds read_config).
    assert "read_config" in _cols(pg_config, "pipelines")
    assert "claim_token" in _cols(pg_config, "pipeline_runs")
    assert "session_version" in _cols(pg_config, "users")
    conn = psycopg2.connect(**pg_config)
    with conn.cursor() as cur:
        cur.execute("SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_pipeline_runs_queued'")
        assert "WHERE" in cur.fetchone()[0], "partial index over QUEUED runs"
    conn.close()
    # The seed tenant exists.
    conn = psycopg2.connect(**pg_config)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM tenants WHERE name = 'default'")
        assert cur.fetchone()[0] == 1
    conn.close()


def test_migrations_match_the_models(pg_config, monkeypatch):
    # L-18: this file only checked a few table and column names, so six server defaults
    # missing from the models (and queued_at's missing server default) went unnoticed.
    # Tests build the schema from the models (create_all), production from the migrations;
    # they must agree.
    import sqlalchemy as sa
    from alembic.autogenerate import compare_metadata
    from alembic.runtime.migration import MigrationContext

    import ferryman.db.models  # noqa: F401  (registers every model)
    from ferryman.db.base import Base

    command.upgrade(_alembic(pg_config, monkeypatch), "head")
    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    try:
        with engine.connect() as conn:
            ctx = MigrationContext.configure(conn, opts={"compare_type": True, "compare_server_default": True})
            diff = compare_metadata(ctx, Base.metadata)
    finally:
        engine.dispose()
    assert diff == [], "\n".join(map(str, diff))


def _alembic(pg_config, monkeypatch):
    url = (
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    monkeypatch.setenv("FERRYMAN_DB_URL", url)
    engine_dir = Path(__file__).resolve().parents[1].parent
    cfg = Config(str(engine_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(engine_dir / "alembic"))
    return cfg


def test_0008_keeps_one_active_run_per_pipeline(pg_config, monkeypatch):
    # The one-active-run index can't be created over existing duplicates. Surplus QUEUED
    # runs are canceled: a started run wins, otherwise the earliest queued.
    cfg = _alembic(pg_config, monkeypatch)
    command.upgrade(cfg, "0007")
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM tenants WHERE name = 'default'")
        (tenant,) = cur.fetchone()
        cur.execute(
            "INSERT INTO source_configs (id, tenant_id, name, connector, config) "
            "VALUES (gen_random_uuid(), %s, 's', 'postgres', '{}') RETURNING id",
            (tenant,),
        )
        (sc,) = cur.fetchone()
        cur.execute(
            "INSERT INTO destination_configs (id, tenant_id, name, connector, config) "
            "VALUES (gen_random_uuid(), %s, 'd', 'postgres', '{}') RETURNING id",
            (tenant,),
        )
        (dc,) = cur.fetchone()
        pipelines = []
        for name in ("a", "b"):
            cur.execute(
                "INSERT INTO pipelines (id, tenant_id, name, source_config_id, destination_config_id, "
                "stream, read_strategy, primary_key_columns, write_mode, delete_strategy, "
                "schedule_type, status) VALUES (gen_random_uuid(), %s, %s, %s, %s, 't', "
                "'FULL_LOAD', '[\"id\"]', 'MERGE', 'IGNORE', 'MANUAL', 'ACTIVE') RETURNING id",
                (tenant, name, sc, dc),
            )
            pipelines.append(cur.fetchone()[0])
        a, b = pipelines
        runs = {
            "a_first": (a, "QUEUED", "2026-01-01"),
            "a_second": (a, "QUEUED", "2026-01-02"),
            "a_done": (a, "SUCCEEDED", "2025-12-31"),
            "b_running": (b, "RUNNING", "2026-01-02"),
            "b_queued": (b, "QUEUED", "2026-01-01"),
        }
        ids = {}
        for key, (pid, status, queued) in runs.items():
            cur.execute(
                "INSERT INTO pipeline_runs (id, tenant_id, pipeline_id, status, queued_at) "
                "VALUES (gen_random_uuid(), %s, %s, %s, %s) RETURNING id",
                (tenant, pid, status, queued),
            )
            ids[key] = cur.fetchone()[0]

    command.upgrade(cfg, "head")

    with conn.cursor() as cur:
        cur.execute("SELECT id, status FROM pipeline_runs")
        status = {str(i): s for i, s in cur.fetchall()}
    conn.close()
    assert status[str(ids["a_first"])] == "QUEUED"
    assert status[str(ids["a_second"])] == "CANCELED"
    assert status[str(ids["a_done"])] == "SUCCEEDED"
    assert status[str(ids["b_running"])] == "RUNNING"
    assert status[str(ids["b_queued"])] == "CANCELED"


def test_0026_moves_a_blob_connections_delimiter_to_its_pipelines(pg_config, monkeypatch):
    # The delimiter is a pipeline's setting now; a connection still holding it would fail its
    # settings check (no csv_delimiter there any more) and its pipelines would read commas.
    import json

    cfg = _alembic(pg_config, monkeypatch)
    command.upgrade(cfg, "0025")
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM tenants WHERE name = 'default'")
        (tenant,) = cur.fetchone()
        sources = {}
        for name, connector, config in (
            ("blob", "azureblob", {"account": "acct", "csv_delimiter": "semicolon", "sas_token": "kv:x"}),
            ("plain", "azureblob", {"account": "acct"}),
            ("pg", "postgres", {"host": "h", "csv_delimiter": "kept"}),
        ):
            cur.execute(
                "INSERT INTO source_configs (id, tenant_id, name, connector, config) "
                "VALUES (gen_random_uuid(), %s, %s, %s, %s) RETURNING id",
                (tenant, name, connector, json.dumps(config)),
            )
            sources[name] = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO destination_configs (id, tenant_id, name, connector, config) "
            "VALUES (gen_random_uuid(), %s, 'd', 'postgres', '{}') RETURNING id",
            (tenant,),
        )
        (dc,) = cur.fetchone()
        pipelines = {}
        for name, source, read_config in (
            ("on-blob", "blob", {"cursor_column": "_file_modified_at"}),
            ("on-blob-bare", "blob", None),
            ("on-plain", "plain", None),
        ):
            cur.execute(
                "INSERT INTO pipelines (id, tenant_id, name, source_config_id, destination_config_id, "
                "stream, read_strategy, primary_key_columns, read_config, write_mode, delete_strategy, "
                "schedule_type, status) VALUES (gen_random_uuid(), %s, %s, %s, %s, 'sales', "
                "'FULL_LOAD', '[\"id\"]', %s, 'MERGE', 'IGNORE', 'MANUAL', 'ACTIVE') RETURNING id",
                (tenant, name, sources[source], dc, json.dumps(read_config) if read_config else None),
            )
            pipelines[name] = cur.fetchone()[0]

    command.upgrade(cfg, "0026")

    with conn.cursor() as cur:
        cur.execute("SELECT name, config FROM source_configs")
        configs = dict(cur.fetchall())
        cur.execute("SELECT name, read_config FROM pipelines")
        read_configs = dict(cur.fetchall())
    conn.close()
    assert configs["blob"] == {"account": "acct", "sas_token": "kv:x"}
    assert configs["plain"] == {"account": "acct"}
    assert configs["pg"] == {"host": "h", "csv_delimiter": "kept"}
    assert read_configs["on-blob"] == {
        "cursor_column": "_file_modified_at",
        "options": {"csv_delimiter": "semicolon"},
    }
    assert read_configs["on-blob-bare"] == {"options": {"csv_delimiter": "semicolon"}}
    assert read_configs["on-plain"] is None


def test_0027_renames_the_stored_names_to_us_spelling_and_back(pg_config, monkeypatch):
    # RunStatus can no longer read CANCELLED, a custom role holding organisation:update would
    # lose the right to rename the organization, and the log would stop naming its renames.
    import json

    cfg = _alembic(pg_config, monkeypatch)
    command.upgrade(cfg, "0026")
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM tenants WHERE name = 'default'")
        (tenant,) = cur.fetchone()
        cur.execute(
            "INSERT INTO source_configs (id, tenant_id, name, connector, config) "
            "VALUES (gen_random_uuid(), %s, 's', 'postgres', '{}') RETURNING id",
            (tenant,),
        )
        (sc,) = cur.fetchone()
        cur.execute(
            "INSERT INTO destination_configs (id, tenant_id, name, connector, config) "
            "VALUES (gen_random_uuid(), %s, 'd', 'postgres', '{}') RETURNING id",
            (tenant,),
        )
        (dc,) = cur.fetchone()
        cur.execute(
            "INSERT INTO pipelines (id, tenant_id, name, source_config_id, destination_config_id, "
            "stream, read_strategy, primary_key_columns, write_mode, delete_strategy, "
            "schedule_type, status) VALUES (gen_random_uuid(), %s, 'p', %s, %s, 'sales', "
            "'FULL_LOAD', '[\"id\"]', 'MERGE', 'IGNORE', 'MANUAL', 'ACTIVE') RETURNING id",
            (tenant, sc, dc),
        )
        (pid,) = cur.fetchone()
        runs = {}
        for status in ("CANCELLED", "SUCCEEDED"):
            cur.execute(
                "INSERT INTO pipeline_runs (id, tenant_id, pipeline_id, status, queued_at) "
                "VALUES (gen_random_uuid(), %s, %s, %s, now()) RETURNING id",
                (tenant, pid, status),
            )
            runs[status] = cur.fetchone()[0]
        roles = {}
        for name, permissions in (
            ("Renamer", ["runs:view", "organisation:update"]),
            ("Viewer", ["runs:view"]),
        ):
            cur.execute(
                "INSERT INTO roles (id, tenant_id, name, permissions) "
                "VALUES (gen_random_uuid(), %s, %s, %s) RETURNING id",
                (tenant, name, json.dumps(permissions)),
            )
            roles[name] = cur.fetchone()[0]
        for action, target_type in (("organisation.update", "organisation"), ("role.update", "role")):
            cur.execute(
                "INSERT INTO audit_events (id, tenant_id, actor_name, action, target_type) "
                "VALUES (gen_random_uuid(), %s, 'a@example.com', %s, %s)",
                (tenant, action, target_type),
            )

    def stored():
        with conn.cursor() as cur:
            cur.execute("SELECT id, status FROM pipeline_runs")
            status = {i: s for i, s in cur.fetchall()}
            cur.execute("SELECT name, permissions FROM roles")
            permissions = dict(cur.fetchall())
            cur.execute("SELECT action, target_type FROM audit_events ORDER BY action")
            events = cur.fetchall()
        return status, permissions, events

    command.upgrade(cfg, "head")
    status, permissions, events = stored()
    assert status[runs["CANCELLED"]] == "CANCELED"
    assert status[runs["SUCCEEDED"]] == "SUCCEEDED"
    assert permissions == {"Renamer": ["runs:view", "organization:update"], "Viewer": ["runs:view"]}
    assert events == [("organization.update", "organization"), ("role.update", "role")]

    command.downgrade(cfg, "0026")
    status, permissions, events = stored()
    conn.close()
    assert status[runs["CANCELLED"]] == "CANCELLED"
    assert permissions == {"Renamer": ["runs:view", "organisation:update"], "Viewer": ["runs:view"]}
    assert events == [("organisation.update", "organisation"), ("role.update", "role")]


def test_0029_makes_one_connections_table_and_back(pg_config, monkeypatch):
    # Every connection keeps its id and its one role, so pipelines still point at it; going
    # back, a connection that became both is a source and a destination under that id.
    cfg = _alembic(pg_config, monkeypatch)
    command.upgrade(cfg, "0028")
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM tenants WHERE name = 'default'")
        (tenant,) = cur.fetchone()
        cur.execute(
            "INSERT INTO source_configs (id, tenant_id, name, connector, config, access_roles) "
            "VALUES (gen_random_uuid(), %s, 's', 'postgres', '{\"host\": \"a\"}', '[]') "
            "RETURNING id",
            (tenant,),
        )
        (sc,) = cur.fetchone()
        cur.execute(
            "INSERT INTO destination_configs (id, tenant_id, name, connector, config) "
            "VALUES (gen_random_uuid(), %s, 'd', 'postgres', '{\"host\": \"b\"}') RETURNING id",
            (tenant,),
        )
        (dc,) = cur.fetchone()
        pipeline = (
            "INSERT INTO pipelines (id, tenant_id, name, source_config_id, destination_config_id, "
            "stream, read_strategy, primary_key_columns, write_mode, delete_strategy, "
            "schedule_type, status) VALUES (gen_random_uuid(), %s, %s, %s, %s, 'sales', "
            "'FULL_LOAD', '[\"id\"]', 'MERGE', 'IGNORE', 'MANUAL', 'ACTIVE')"
        )
        cur.execute(pipeline, (tenant, "p", sc, dc))

    command.upgrade(cfg, "0029")
    with conn.cursor() as cur:
        cur.execute("SELECT id, name, is_source, is_destination, config, access_roles FROM connections")
        rows = {r[0]: r[1:] for r in cur.fetchall()}
        assert rows == {
            sc: ("s", True, False, {"host": "a"}, []),
            dc: ("d", False, True, {"host": "b"}, None),
        }
        # A connection has a role; and a pipeline may read from and write to the same one.
        with pytest.raises(psycopg2.errors.CheckViolation):
            cur.execute("UPDATE connections SET is_source = false WHERE id = %s", (sc,))
        cur.execute("UPDATE connections SET is_destination = true WHERE id = %s", (sc,))
        cur.execute(pipeline, (tenant, "loop", sc, sc))
        with pytest.raises(psycopg2.errors.ForeignKeyViolation):
            cur.execute(pipeline, (tenant, "dangling", sc, uuid.uuid4().hex))

    command.downgrade(cfg, "0028")
    with conn.cursor() as cur:
        cur.execute("SELECT id, name FROM source_configs")
        assert dict(cur.fetchall()) == {sc: "s"}
        cur.execute("SELECT id, name FROM destination_configs")
        assert dict(cur.fetchall()) == {sc: "s", dc: "d"}
        cur.execute("SELECT name FROM pipelines ORDER BY name")
        assert [r[0] for r in cur.fetchall()] == ["loop", "p"]
    conn.close()


def test_0031_lowercases_emails_and_stops_on_two_that_would_become_one(pg_config, monkeypatch):
    # Sign-in now trims and lowercases what it looks up, so a stored "Bob@Example.com" could
    # never sign in again; two emails differing only in case can't both become lowercase.
    cfg = _alembic(pg_config, monkeypatch)
    command.upgrade(cfg, "0030")
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    user = (
        "INSERT INTO users (id, tenant_id, email, password_hash) "
        "VALUES (gen_random_uuid(), (SELECT id FROM tenants WHERE name = 'default'), %s, 'h')"
    )
    with conn.cursor() as cur:
        cur.execute(user, (" Bob@Example.com",))
        cur.execute(user, ("\tCy@Example.com\n",))
        cur.execute(user, ("ann@example.com",))
        cur.execute(user, ("ANN@example.com",))
        cur.execute(user, ("dee@example.com",))
        cur.execute(user, ("\tDee@example.com\n",))

    with pytest.raises(RuntimeError, match="ann@example.com, dee@example.com. Delete or rename"):
        command.upgrade(cfg, "0031")

    with conn.cursor() as cur:
        cur.execute("DELETE FROM users WHERE email IN ('ANN@example.com', 'dee@example.com')")
    command.upgrade(cfg, "0031")
    with conn.cursor() as cur:
        cur.execute("SELECT email FROM users ORDER BY email")
        assert [r[0] for r in cur.fetchall()] == [
            "ann@example.com",
            "bob@example.com",
            "cy@example.com",
            "dee@example.com",
        ]
    conn.close()


def test_0032_renames_connections_that_share_a_name_then_keeps_names_unique(pg_config, monkeypatch):
    # The oldest keeps its name; the others take the next free "name (n)", so a name already
    # taken (here "pg (2)") is skipped.
    cfg = _alembic(pg_config, monkeypatch)
    command.upgrade(cfg, "0031")
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    connection = (
        "INSERT INTO connections (id, tenant_id, name, connector, is_source, is_destination, config, "
        "created_at) VALUES (gen_random_uuid(), (SELECT id FROM tenants WHERE name = 'default'), %s, "
        "'postgres', true, false, '{}', %s) RETURNING id"
    )
    with conn.cursor() as cur:
        ids = {}
        for key, name, at in [
            ("first", "pg", "2026-01-01"),
            ("second", "pg", "2026-01-02"),
            ("third", "pg", "2026-01-03"),
            ("taken", "pg (2)", "2026-01-04"),
        ]:
            cur.execute(connection, (name, at))
            ids[key] = cur.fetchone()[0]

    command.upgrade(cfg, "0032")
    with conn.cursor() as cur:
        cur.execute("SELECT id, name FROM connections")
        names = dict(cur.fetchall())
        assert [names[ids[k]] for k in ("first", "second", "third", "taken")] == ["pg", "pg (3)", "pg (4)", "pg (2)"]
        with pytest.raises(psycopg2.errors.UniqueViolation):
            cur.execute(connection, ("pg", "2026-01-05"))

    command.downgrade(cfg, "0031")
    with conn.cursor() as cur:
        cur.execute(connection, ("pg", "2026-01-05"))
    conn.close()


def test_0033_records_every_existing_pipeline_for_slot_cleanup(pg_config, monkeypatch):
    # Of any read strategy: one that left CDC may still hold its slot, which cleanup may drop.
    cfg = _alembic(pg_config, monkeypatch)
    command.upgrade(cfg, "0032")
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM tenants WHERE name = 'default'")
        (tenant,) = cur.fetchone()
        cur.execute(
            "INSERT INTO connections (id, tenant_id, name, connector, is_source, is_destination, config) "
            "VALUES (gen_random_uuid(), %s, 'pg', 'postgres', true, true, '{}') RETURNING id",
            (tenant,),
        )
        (c,) = cur.fetchone()
        ids = []
        for name, strategy in [("cdc", "CDC"), ("full", "FULL_LOAD")]:
            cur.execute(
                "INSERT INTO pipelines (id, tenant_id, name, source_config_id, destination_config_id, "
                "stream, read_strategy, primary_key_columns, write_mode, delete_strategy, "
                "schedule_type, status) VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, "
                "%s, '[\"id\"]', 'MERGE', 'IGNORE', 'MANUAL', 'ACTIVE') RETURNING id",
                (tenant, name, c, c, name, strategy),
            )
            ids.append(cur.fetchone()[0])

    command.upgrade(cfg, "0033")
    with conn.cursor() as cur:
        cur.execute("SELECT pipeline_id FROM pipeline_slots")
        assert sorted(r[0] for r in cur.fetchall()) == sorted(ids)

    command.downgrade(cfg, "0032")
    assert "pipeline_slots" not in _tables(pg_config)
    conn.close()


def test_0043_and_0044_make_memberships_then_teams_of_the_roles_access_named(pg_config, monkeypatch):
    # A user's organization and role become a membership (#526). A connection or cloud credential
    # restricted to roles is restricted to teams of the same names, holding who had each role, so
    # nobody gains or loses the use of one by upgrading (#525).
    cfg = _alembic(pg_config, monkeypatch)
    command.upgrade(cfg, "0042")
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    gone = str(uuid.uuid4())
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM tenants WHERE name = 'default'")
        (tenant,) = cur.fetchone()
        cur.execute(
            "INSERT INTO roles (id, tenant_id, name, permissions) "
            "VALUES (gen_random_uuid(), %s, 'Analysts', '[]') RETURNING id",
            (tenant,),
        )
        analysts = str(cur.fetchone()[0])
        users = {}
        for email, role in [("admin@x.com", "ADMIN"), ("m@x.com", "MEMBER"), ("a@x.com", analysts)]:
            cur.execute(
                "INSERT INTO users (id, tenant_id, email, password_hash, role) "
                "VALUES (gen_random_uuid(), %s, %s, 'h', %s) RETURNING id",
                (tenant, email, role),
            )
            users[email] = cur.fetchone()[0]
        connection = (
            "INSERT INTO connections (id, tenant_id, name, connector, is_source, is_destination, config, "
            "access_roles) VALUES (gen_random_uuid(), %s, %s, 'postgres', true, false, '{}', %s)"
        )
        cur.execute(connection, (tenant, "open", None))
        cur.execute(connection, (tenant, "admins", "[]"))
        cur.execute(connection, (tenant, "both", f'["MEMBER", "{analysts}", "{gone}"]'))
        cur.execute(
            "INSERT INTO secrets (id, tenant_id, name, ciphertext) "
            "VALUES (gen_random_uuid(), %s, 'cloud:lake', 'x') RETURNING id",
            (tenant,),
        )
        cur.execute(
            "INSERT INTO cloud_credentials (id, tenant_id, name, provider, settings, secret_id, access_roles) "
            "VALUES (gen_random_uuid(), %s, 'lake', 'azure', '{}', %s, %s)",
            (tenant, cur.fetchone()[0], f'["{analysts}"]'),
        )

    command.upgrade(cfg, "0044")

    assert not {"tenant_id", "role"} & _cols(pg_config, "users")
    with conn.cursor() as cur:
        cur.execute("SELECT user_id, tenant_id, role FROM memberships")
        assert sorted(cur.fetchall()) == sorted(
            [
                (users["admin@x.com"], tenant, "ADMIN"),
                (users["m@x.com"], tenant, "MEMBER"),
                (users["a@x.com"], tenant, analysts),
            ]
        )
        cur.execute("SELECT name, id::text FROM teams WHERE tenant_id = %s", (tenant,))
        teams = dict(cur.fetchall())
        assert sorted(teams) == ["Analysts", "Member"]
        cur.execute("SELECT t.name, m.user_id FROM team_members m JOIN teams t ON t.id = m.team_id")
        assert sorted(cur.fetchall()) == sorted([("Analysts", users["a@x.com"]), ("Member", users["m@x.com"])])
        cur.execute("SELECT name, access_teams FROM connections")
        assert dict(cur.fetchall()) == {
            "open": None,
            "admins": [],
            "both": sorted([teams["Analysts"], teams["Member"]]),
        }
        cur.execute("SELECT access_teams FROM cloud_credentials")
        assert cur.fetchall() == [([teams["Analysts"]],)]

    command.downgrade(cfg, "0043")
    assert "teams" not in _tables(pg_config)
    with conn.cursor() as cur:
        # Back, a restricted one is for admins only: the teams' members are not made roles again.
        cur.execute("SELECT name, access_roles FROM connections")
        assert dict(cur.fetchall()) == {"open": None, "admins": [], "both": []}

    command.downgrade(cfg, "0042")
    with conn.cursor() as cur:
        cur.execute("SELECT email, tenant_id, role FROM users")
        assert sorted(cur.fetchall()) == sorted(
            [("admin@x.com", tenant, "ADMIN"), ("m@x.com", tenant, "MEMBER"), ("a@x.com", tenant, analysts)]
        )
    conn.close()


def test_0044_keeps_two_roles_told_apart_by_a_capital_as_two_teams(pg_config, monkeypatch):
    # The roles' constraint took "Finance" beside "finance"; a team's index doesn't. One team for
    # both would hand each role's users what was restricted to the other.
    cfg = _alembic(pg_config, monkeypatch)
    command.upgrade(cfg, "0043")
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM tenants WHERE name = 'default'")
        (tenant,) = cur.fetchone()
        roles, users = {}, {}
        for name in ("Finance", "finance"):
            cur.execute(
                "INSERT INTO roles (id, tenant_id, name, permissions) "
                "VALUES (gen_random_uuid(), %s, %s, '[]') RETURNING id",
                (tenant, name),
            )
            roles[name] = str(cur.fetchone()[0])
            cur.execute(
                "INSERT INTO users (id, email, password_hash) VALUES (gen_random_uuid(), %s, 'h') RETURNING id",
                (f"{name}@x.com",),
            )
            users[name] = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO memberships (user_id, tenant_id, role) VALUES (%s, %s, %s)",
                (users[name], tenant, roles[name]),
            )
        connection = (
            "INSERT INTO connections (id, tenant_id, name, connector, is_source, is_destination, config, "
            "access_roles) VALUES (gen_random_uuid(), %s, %s, 'postgres', true, false, '{}', %s)"
        )
        cur.execute(connection, (tenant, "upper", f'["{roles["Finance"]}"]'))
        cur.execute(connection, (tenant, "lower", f'["{roles["finance"]}"]'))

    command.upgrade(cfg, "0044")

    with conn.cursor() as cur:
        cur.execute("SELECT name, id::text FROM teams WHERE tenant_id = %s", (tenant,))
        teams = dict(cur.fetchall())
        assert sorted(teams) == ["Finance", "finance (2)"]
        cur.execute("SELECT t.name, m.user_id FROM team_members m JOIN teams t ON t.id = m.team_id")
        assert sorted(cur.fetchall()) == sorted([("Finance", users["Finance"]), ("finance (2)", users["finance"])])
        cur.execute("SELECT name, access_teams FROM connections")
        assert dict(cur.fetchall()) == {"upper": [teams["Finance"]], "lower": [teams["finance (2)"]]}
    conn.close()


def test_0049_keeps_each_account_in_the_organization_it_joined_first(pg_config, monkeypatch):
    cfg = _alembic(pg_config, monkeypatch)
    command.upgrade(cfg, "0048")
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM tenants WHERE name = 'default'")
        (first,) = cur.fetchone()
        cur.execute("INSERT INTO tenants (id, name) VALUES (gen_random_uuid(), 'Second') RETURNING id")
        (second,) = cur.fetchone()
        cur.execute("INSERT INTO tenants (id, name) VALUES (gen_random_uuid(), 'Emptied') RETURNING id")
        (emptied,) = cur.fetchone()
        users = {}
        for email in ["both@x.com", "second@x.com", "nowhere@x.com"]:
            cur.execute(
                "INSERT INTO users (id, email, password_hash) VALUES (gen_random_uuid(), %s, 'h') RETURNING id",
                (email,),
            )
            users[email] = cur.fetchone()[0]
        member = "INSERT INTO memberships (user_id, tenant_id, role, created_at) VALUES (%s, %s, %s, %s)"
        cur.execute(member, (users["both@x.com"], second, "MEMBER", "2026-11-27T10:00:00Z"))
        cur.execute(member, (users["both@x.com"], first, "ADMIN", "2026-11-26T10:00:00Z"))
        cur.execute(member, (users["both@x.com"], emptied, "ADMIN", "2026-11-28T10:00:00Z"))
        cur.execute(member, (users["second@x.com"], second, "MEMBER", "2026-11-27T10:00:00Z"))
        teams = {}
        for tenant, name in [(first, "Here"), (second, "There")]:
            cur.execute(
                "INSERT INTO teams (id, tenant_id, name) VALUES (gen_random_uuid(), %s, %s) RETURNING id",
                (tenant, name),
            )
            teams[name] = cur.fetchone()[0]
        for team, email in [("Here", "both@x.com"), ("There", "both@x.com"), ("There", "second@x.com")]:
            cur.execute("INSERT INTO team_members (team_id, user_id) VALUES (%s, %s)", (teams[team], users[email]))
        cur.execute(
            "INSERT INTO roles (id, tenant_id, name, permissions) "
            "VALUES (gen_random_uuid(), %s, 'Makers', '[\"organization:create\", \"jobs:view\"]')",
            (second,),
        )
        for tenant in (first, second, emptied):
            cur.execute(
                "INSERT INTO connections (id, tenant_id, name, connector, is_source, is_destination, config) "
                "VALUES (gen_random_uuid(), %s, 'pg', 'postgres', true, true, '{}') RETURNING id",
                (tenant,),
            )
            (c,) = cur.fetchone()
            cur.execute(
                "INSERT INTO pipelines (id, tenant_id, name, source_config_id, destination_config_id, "
                "stream, read_strategy, primary_key_columns, write_mode, delete_strategy, "
                "schedule_type, status) VALUES (gen_random_uuid(), %s, 'p', %s, %s, 't', "
                "'FULL_LOAD', '[\"id\"]', 'MERGE', 'IGNORE', 'MANUAL', 'ACTIVE')",
                (tenant, c, c),
            )
            cur.execute(
                "INSERT INTO jobs (id, tenant_id, name, schedule_type, status) "
                "VALUES (gen_random_uuid(), %s, 'j', 'MANUAL', 'ACTIVE')",
                (tenant,),
            )

    command.upgrade(cfg, "0049")

    assert "memberships" not in _tables(pg_config)
    with conn.cursor() as cur:
        cur.execute("SELECT email, tenant_id, role FROM users")
        assert sorted(cur.fetchall()) == sorted([("both@x.com", first, "ADMIN"), ("second@x.com", second, "MEMBER")])
        cur.execute(
            "SELECT t.name, u.email FROM team_members m JOIN teams t ON t.id = m.team_id JOIN users u ON u.id = m.user_id"
        )
        assert sorted(cur.fetchall()) == [("Here", "both@x.com"), ("There", "second@x.com")]
        cur.execute("SELECT permissions FROM roles WHERE name = 'Makers'")
        assert cur.fetchall() == [(["jobs:view"],)]
        for table in ("pipelines", "jobs", "connections"):
            cur.execute(f"SELECT tenant_id, status FROM {table}")  # noqa: S608
            # Only the oldest organization with a user keeps running: nothing checks its tables
            # against another's.
            assert sorted(cur.fetchall()) == sorted([(first, "ACTIVE"), (second, "PAUSED"), (emptied, "PAUSED")])
        cur.execute("INSERT INTO tenants (id, name) VALUES (gen_random_uuid(), 'second')")

    with pytest.raises(Exception, match="uq_tenants_name"):
        command.downgrade(cfg, "0048")
    with conn.cursor() as cur:
        cur.execute("DELETE FROM tenants WHERE name = 'second'")
    command.downgrade(cfg, "0048")
    assert not {"tenant_id", "role"} & _cols(pg_config, "users")
    with conn.cursor() as cur:
        cur.execute("SELECT u.email, m.tenant_id, m.role FROM memberships m JOIN users u ON u.id = m.user_id")
        assert sorted(cur.fetchall()) == sorted([("both@x.com", first, "ADMIN"), ("second@x.com", second, "MEMBER")])
    conn.close()


def test_0050_takes_the_databases_words_out_of_job_runs_a_sql_step_ended(pg_config, monkeypatch):
    cfg = _alembic(pg_config, monkeypatch)
    command.upgrade(cfg, "0049")
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    steps = '[{"kind": "PIPELINE", "name": "orders"}, {"kind": "SQL", "name": "build (daily)"}]'
    quoted = "Key (email)=(alice@corp.test) already exists.\nDETAIL: more"
    messages = {
        "retried": f"Step 2 (build (daily)) failed after 2 attempts: {quoted}",
        "repeat": f"Step 2 (build (daily)) stopped on an error that a retry would repeat: {quoted}",
        "pipeline": "Step 1 (orders) failed after 1 attempt: could not connect",
        "other": "Step 2 (build (daily)): its connection no longer exists.",
        # Steps side by side end a run together, each with a sentence, in either order.
        "after": f"Step 1 (orders) failed after 1 attempt: boom Step 2 (build (daily)) failed after 1 attempt: {quoted}",
        "before": f"Step 1 (build (daily)) failed after 1 attempt: {quoted} Step 2 (orders): its run was canceled.",
        # A row the database quotes can hold anything, another step's opening among it.
        "quoted": "Step 1 (build (daily)) failed after 1 attempt: Key (note)=(see Step 2 (orders) failed after "
        "1 attempt: alice@corp.test) already exists.",
    }
    flipped = '[{"kind": "SQL", "name": "build (daily)"}, {"kind": "PIPELINE", "pipeline_name": "orders"}]'
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM tenants WHERE name = 'default'")
        (tenant,) = cur.fetchone()
        cur.execute(
            "INSERT INTO jobs (id, tenant_id, name, schedule_type, status) "
            "VALUES (gen_random_uuid(), %s, 'j', 'MANUAL', 'ACTIVE') RETURNING id",
            (tenant,),
        )
        (job,) = cur.fetchone()
        ids = {}
        for key, message in messages.items():
            cur.execute(
                "INSERT INTO job_runs (id, tenant_id, job_id, status, steps, error_message) "
                "VALUES (gen_random_uuid(), %s, %s, 'FAILED', %s, %s) RETURNING id",
                (tenant, job, flipped if key in ("before", "quoted") else steps, message),
            )
            ids[cur.fetchone()[0]] = key

    command.upgrade(cfg, "0050")

    with conn.cursor() as cur:
        cur.execute("SELECT id, error_message FROM job_runs")
        after = {ids[run]: message for run, message in cur.fetchall()}
    assert after == {
        "retried": "Step 2 (build (daily)) failed after 2 attempts. Its error is on the step.",
        "repeat": "Step 2 (build (daily)) stopped on an error that a retry would repeat. Its error is on the step.",
        "pipeline": messages["pipeline"],
        "other": messages["other"],
        "after": "Step 2 (build (daily)) failed after 1 attempt. Its error is on the step.",
        "before": "Step 1 (build (daily)) failed after 1 attempt. Its error is on the step.",
        "quoted": "Step 1 (build (daily)) failed after 1 attempt. Its error is on the step.",
    }
    conn.close()


def test_0058_names_the_run_events_recorded_with_only_an_id(pg_config, monkeypatch):
    cfg = _alembic(pg_config, monkeypatch)
    command.upgrade(cfg, "0057")
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM tenants WHERE name = 'default'")
        (tenant,) = cur.fetchone()
        cur.execute(
            "INSERT INTO connections (id, tenant_id, name, connector, config, is_source, is_destination) "
            "VALUES (gen_random_uuid(), %s, 'warehouse', 'postgres', '{}', true, true) RETURNING id",
            (tenant,),
        )
        connection = str(cur.fetchone()[0])
        cur.execute(
            "INSERT INTO pipelines (id, tenant_id, name, source_config_id, destination_config_id, stream, "
            "primary_key_columns, read_strategy, write_mode, delete_strategy, schedule_type, schedule_config, status) "
            "VALUES (gen_random_uuid(), %s, 'orders', %s, %s, 'orders', '[\"id\"]', 'FULL_LOAD', 'MERGE', 'IGNORE', "
            "'MANUAL', '{}', 'ACTIVE') RETURNING id",
            (tenant, connection, connection),
        )
        pipeline = str(cur.fetchone()[0])
        cur.execute(
            "INSERT INTO jobs (id, tenant_id, name, schedule_type, status) "
            "VALUES (gen_random_uuid(), %s, 'nightly', 'MANUAL', 'ACTIVE') RETURNING id",
            (tenant,),
        )
        job = str(cur.fetchone()[0])
        gone = "00000000-0000-0000-0000-000000000001"
        moved = {"from": "start", "because": "connection.update"}
        events = {
            "run": ("run.trigger", "run", gone, None, {"pipeline_id": pipeline}),
            "run of a deleted pipeline": ("run.cancel", "run", gone, None, {"pipeline_id": gone}),
            "job run": ("job_run.retry", "job_run", gone, None, {"job_id": job, "from_step": 2}),
            "schema": ("connection.create_namespace", "connection", connection, None, {"namespace": "sales"}),
            "restart": ("pipeline.restart", "pipeline", pipeline, "orders", moved | {"connection_id": connection}),
            "restart asked for": ("pipeline.restart", "pipeline", pipeline, "orders", {"from": "start"}),
            "already named": ("run.trigger", "run", gone, "as it was", {"pipeline_id": pipeline}),
            "no detail": ("auth.login", "user", gone, "a@b.c", None),
        }
        ids = {}
        for key, (action, kind, target, name, detail) in events.items():
            cur.execute(
                "INSERT INTO audit_events (id, tenant_id, actor_name, action, target_type, target_id, target_name, "
                "detail) VALUES (gen_random_uuid(), %s, 'a@b.c', %s, %s, %s, %s, %s) RETURNING id",
                (tenant, action, kind, target, name, json.dumps(detail)),
            )
            ids[cur.fetchone()[0]] = key

    command.upgrade(cfg, "0058")

    with conn.cursor() as cur:
        cur.execute("SELECT id, target_name, detail FROM audit_events")
        after = {ids[event]: (name, detail) for event, name, detail in cur.fetchall() if event in ids}
    assert after == {
        "run": ("orders", {"pipeline_id": pipeline}),
        "run of a deleted pipeline": (None, {"pipeline_id": gone}),
        "job run": ("nightly", {"job_id": job, "from_step": 2}),
        "schema": ("warehouse", {"namespace": "sales"}),
        "restart": ("orders", moved | {"connection_id": connection, "connection_name": "warehouse"}),
        "restart asked for": ("orders", {"from": "start"}),
        "already named": ("as it was", {"pipeline_id": pipeline}),
        "no detail": ("a@b.c", None),
    }
    conn.close()


def test_0061_copies_the_schema_changes_of_the_runs_still_kept(pg_config, monkeypatch):
    cfg = _alembic(pg_config, monkeypatch)
    command.upgrade(cfg, "0060")
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    added = [{"column": "email", "change": "added", "to": "text"}]
    left = [{"column": "legacy", "change": "no_longer_in_source"}]
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM tenants WHERE name = 'default'")
        (tenant,) = cur.fetchone()
        cur.execute(
            "INSERT INTO connections (id, tenant_id, name, connector, config, is_source, is_destination) "
            "VALUES (gen_random_uuid(), %s, 'warehouse', 'postgres', '{}', true, true) RETURNING id",
            (tenant,),
        )
        (connection,) = cur.fetchone()
        cur.execute(
            "INSERT INTO pipelines (id, tenant_id, name, source_config_id, destination_config_id, stream, "
            "primary_key_columns, read_strategy, write_mode, delete_strategy, schedule_type, schedule_config, status) "
            "VALUES (gen_random_uuid(), %s, 'orders', %s, %s, 'orders', '[\"id\"]', 'FULL_LOAD', 'MERGE', 'IGNORE', "
            "'MANUAL', '{}', 'ACTIVE') RETURNING id",
            (tenant, connection, connection),
        )
        (pipeline,) = cur.fetchone()
        # What a run held, and when it was queued and started.
        runs = {
            "started": (json.dumps(added), "2026-11-01 10:00+00", "2026-11-01 10:05+00"),
            "never started": (json.dumps(left), "2026-11-02 10:00+00", None),
            "empty list": ("[]", "2026-11-03 10:00+00", None),
            "json null": ("null", "2026-11-04 10:00+00", None),
            "nothing": (None, "2026-11-05 10:00+00", None),
        }
        ids = {}
        for key, (changes, queued, started) in runs.items():
            cur.execute(
                "INSERT INTO pipeline_runs (id, tenant_id, pipeline_id, status, queued_at, started_at, "
                "schema_changes) VALUES (gen_random_uuid(), %s, %s, 'SUCCEEDED', %s, %s, %s) RETURNING id",
                (tenant, pipeline, queued, started, changes),
            )
            ids[key] = cur.fetchone()[0]

    command.upgrade(cfg, "0061")
    with conn.cursor() as cur:
        cur.execute(
            "SELECT run_id, tenant_id, pipeline_id, changes, changed_at AT TIME ZONE 'UTC' "
            "FROM schema_change_events ORDER BY changed_at"
        )
        copied = cur.fetchall()
    # Only the runs that changed something, each at its start, or when it was queued if it never started.
    assert copied == [
        (ids["started"], tenant, pipeline, added, datetime(2026, 11, 1, 10, 5)),
        (ids["never started"], tenant, pipeline, left, datetime(2026, 11, 2, 10, 0)),
    ]
    # The purge's own statement: a run can go once its row is let go of.
    with conn.cursor() as cur:
        cur.execute("UPDATE schema_change_events SET run_id = NULL WHERE run_id = %s", (ids["started"],))
        cur.execute("DELETE FROM pipeline_runs WHERE id = %s", (ids["started"],))

    command.downgrade(cfg, "0060")
    assert "schema_change_events" not in _tables(pg_config)
    conn.close()


def test_a_percent_sign_in_the_password_neither_stops_migrations_nor_is_printed(pg_config, monkeypatch):
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("DROP ROLE IF EXISTS percent")
        cur.execute("CREATE ROLE percent SUPERUSER LOGIN PASSWORD 'p%w@d'")
    conn.close()
    monkeypatch.setenv(
        "FERRYMAN_DB_URL",
        f"postgresql+psycopg2://percent:p%25w%40d@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}",
    )
    engine_dir = Path(__file__).resolve().parents[1].parent
    cfg = Config(str(engine_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(engine_dir / "alembic"))

    command.current(cfg)
