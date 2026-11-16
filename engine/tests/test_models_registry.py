import subprocess
import sys


def test_importing_one_model_registers_full_metadata():
    # Regression: importing any single model module must register the whole mapper
    # registry, so FKs (e.g. secrets.tenant_id -> tenants) resolve in processes — the API,
    # worker, scheduler — that don't import every model. Run in a fresh interpreter so the
    # test suite's own imports can't mask it.
    code = (
        "import importlib, pkgutil\n"
        "import ferryman.db.models.secret\n"
        "import ferryman.db.models as models\n"
        "from ferryman.db.base import Base\n"
        "registered = set(Base.metadata.tables)\n"
        "need = {'tenants', 'users', 'secrets', 'pipelines', 'pipeline_runs', 'connections', 'run_claims'}\n"
        "assert not need - registered, f'missing tables: {need - registered}'\n"
        # Every module in db/models is imported by the package: alembic and create_all rely on it.
        "for m in pkgutil.iter_modules(models.__path__):\n"
        "    importlib.import_module(f'ferryman.db.models.{m.name}')\n"
        "late = set(Base.metadata.tables) - registered\n"
        "assert not late, f'not imported in db/models/__init__.py: {late}'\n"
        "print('ok')\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout
