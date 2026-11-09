from sqlalchemy import create_engine, Engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker, Session

# Bounds on a control-plane connection whose server has gone (a failover, a dropped network
# path): with none, a query on one blocked for over 400 seconds in a test and a scheduler
# tick sat on one for about four and a half minutes, ignoring SIGTERM throughout.
# tcp_user_timeout ends a request the server never acknowledges; the keepalives find a dead
# peer while a long query is quietly running. Neither limits how long a query may take.
POSTGRES_CONNECT_ARGS = {
    "connect_timeout": 10,
    "tcp_user_timeout": 30_000,
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
}


def build_engine(db_url: str) -> Engine:
    connect_args = POSTGRES_CONNECT_ARGS if make_url(db_url).get_backend_name() == "postgresql" else {}
    return create_engine(db_url, pool_pre_ping=True, connect_args=connect_args)


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, class_=Session)
