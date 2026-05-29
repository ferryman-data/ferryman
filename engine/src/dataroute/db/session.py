from sqlalchemy import create_engine, Engine
from sqlalchemy.orm import sessionmaker, Session


def build_engine(db_url: str) -> Engine:
    return create_engine(db_url, pool_pre_ping=True)


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, class_=Session)
