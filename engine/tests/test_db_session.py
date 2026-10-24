from dataroute.db.session import build_engine


def test_build_engine_enables_pre_ping():
    engine = build_engine("postgresql://localhost/dataroute")
    assert engine.pool._pre_ping is True
    engine.dispose()


def test_a_postgres_engine_bounds_a_connection_whose_server_has_gone(mocker):
    # Measured against a real server behind dropped packets: a query blocked for over 400s
    # before, and errors after 30s with these; a 75s pg_sleep still completes.
    create = mocker.patch("dataroute.db.session.create_engine")
    build_engine("postgresql://localhost/dataroute")
    args = create.call_args.kwargs["connect_args"]
    assert args["connect_timeout"] == 10
    assert args["tcp_user_timeout"] == 30_000
    assert args["keepalives"] == 1


def test_a_sqlite_engine_gets_no_libpq_options():
    engine = build_engine("sqlite://")
    with engine.connect():
        pass
    engine.dispose()
