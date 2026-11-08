import importlib.util

import dataroute.api.security


def test_production_hashes_passwords_with_strong_argon2_parameters():
    # The test suite swaps in the cheapest parameters (tests/conftest.py); a fresh copy of the
    # module is what production runs. At least OWASP's argon2id minimum: 19 MiB, 2 passes.
    spec = importlib.util.spec_from_file_location("fresh_security", dataroute.api.security.__file__)
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    assert fresh._ph.memory_cost >= 19 * 1024
    assert fresh._ph.time_cost >= 2
    assert fresh.DUMMY_HASH.startswith("$argon2id$")
    assert fresh.verify_password(fresh.hash_password("pw"), "pw")
