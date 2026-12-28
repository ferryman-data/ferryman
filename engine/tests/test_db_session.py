from ferryman.db.session import build_engine


def test_build_engine_enables_pre_ping():
    engine = build_engine("postgresql://localhost/ferryman")
    assert engine.pool._pre_ping is True
    engine.dispose()


def test_a_postgres_engine_bounds_a_connection_whose_server_has_gone(mocker):
    # Measured against a real server behind dropped packets: a query blocked for over 400s
    # before, and errors after 30s with these; a 75s pg_sleep still completes.
    create = mocker.patch("ferryman.db.session.create_engine")
    build_engine("postgresql://localhost/ferryman")
    args = create.call_args.kwargs["connect_args"]
    assert args["connect_timeout"] == 10
    assert args["tcp_user_timeout"] == 30_000
    assert args["keepalives"] == 1


def test_a_sqlite_engine_gets_no_libpq_options():
    engine = build_engine("sqlite://")
    with engine.connect():
        pass
    engine.dispose()


def test_a_unique_violation_is_told_from_another_constraints_refusal(session, tenant):
    import uuid

    import pytest
    import sqlalchemy as sa
    from sqlalchemy.exc import IntegrityError

    from ferryman.db.models.team import Team, TeamMember
    from ferryman.db.session import is_unique_violation

    session.add(Team(tenant_id=tenant.id, name="analysts"))
    session.commit()
    with pytest.raises(IntegrityError) as twice:
        session.execute(sa.insert(Team).values(id=uuid.uuid4(), tenant_id=tenant.id, name="analysts"))
    session.rollback()
    assert is_unique_violation(twice.value)
    with pytest.raises(IntegrityError) as orphan:
        session.execute(sa.insert(TeamMember).values(team_id=tenant.id, user_id=tenant.id))
    session.rollback()
    assert not is_unique_violation(orphan.value)


def test_text_from_outside_is_made_storable():
    # PostgreSQL takes no NUL in text, and psycopg2 refuses one, or a lone surrogate, with a
    # ValueError.
    from ferryman.db.session import storable

    assert storable("caf\u00e9 \x00 \ud800!") == "caf\u00e9 \ufffd ?!"
