import os

# a backend importja előtt kell beállítani, mert az már importkor olvassa
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["LOG_LEVEL"] = "INFO"
os.environ["MAINTENANCE_MODE"] = "false"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from backend.database import get_session, make_engine
from backend.main import app
from backend.models import Base


@pytest.fixture
def session_factory(tmp_path):
    """Minden teszthez új, üres SQLite-adatbázist készít."""
    engine = make_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()


@pytest.fixture
def client(session_factory):
    """API-kliens, ami a tesztadatbázissal dolgozik."""

    def get_test_session():
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = get_test_session
    yield TestClient(app)
    app.dependency_overrides.clear()
