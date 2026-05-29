from dataroute.db.session import build_engine


def test_build_engine_enables_pre_ping():
    engine = build_engine("postgresql://localhost/dataroute")
    assert engine.pool._pre_ping is True
    engine.dispose()
