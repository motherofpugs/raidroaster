"""Adatbázis-kapcsolat és session."""

from collections.abc import Iterator

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from backend.config import load_settings
from backend.models import Base


def make_engine(database_url: str) -> Engine:
    """Engine-t készít, SQLite-nál bekapcsolja az idegen kulcsok ellenőrzését."""
    if not database_url.startswith("sqlite"):
        return create_engine(database_url, pool_pre_ping=True)

    engine = create_engine(database_url, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys = ON")

    return engine


engine = make_engine(load_settings().database_url)
SessionLocal = sessionmaker(bind=engine)


def init_db() -> None:
    """Létrehozza a hiányzó táblákat."""
    Base.metadata.create_all(engine)


def get_session() -> Iterator[Session]:
    """Kérésenként új sessiont ad, a végén lezárja."""
    with SessionLocal() as session:
        yield session
