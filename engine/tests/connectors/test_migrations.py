from pathlib import Path

import psycopg2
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
        cur.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
        )
        tables = {r[0] for r in cur.fetchall()}
    conn.close()
    return tables


def test_migrations_apply_to_real_postgres(pg_config, monkeypatch):
    url = (
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    monkeypatch.setenv("DATAROUTE_DB_URL", url)

    engine_dir = Path(__file__).resolve().parents[1].parent
    cfg = Config(str(engine_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(engine_dir / "alembic"))

    command.upgrade(cfg, "head")

    assert {
        "tenants", "source_configs", "destination_configs",
        "pipelines", "pipeline_runs", "run_claims",
    } <= _tables(pg_config)
    # Both migrations applied (0002 adds read_config).
    assert "read_config" in _cols(pg_config, "pipelines")
    assert "claim_token" in _cols(pg_config, "pipeline_runs")
    # The seed tenant exists.
    conn = psycopg2.connect(**pg_config)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM tenants WHERE name = 'default'")
        assert cur.fetchone()[0] == 1
    conn.close()
