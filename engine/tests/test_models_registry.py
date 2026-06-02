import subprocess
import sys


def test_importing_one_model_registers_full_metadata():
    # Regression: importing any single model module must register the whole mapper
    # registry, so FKs (e.g. secrets.tenant_id -> tenants) resolve in processes — the API,
    # worker, scheduler — that don't import every model. Run in a fresh interpreter so the
    # test-suite conftest (which imports all models) can't mask it.
    code = (
        "import dataroute.db.models.secret\n"
        "from dataroute.db.base import Base\n"
        "need = {'tenants', 'users', 'secrets', 'pipelines', 'pipeline_runs',"
        " 'source_configs', 'destination_configs', 'run_claims'}\n"
        "missing = need - set(Base.metadata.tables)\n"
        "assert not missing, f'missing tables: {missing}'\n"
        "print('ok')\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout
