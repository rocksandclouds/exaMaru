import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

TEST_DB_URL = os.environ.get(
    "EXAMARU_TEST_DATABASE_URL",
    "postgresql+psycopg://examaru:examaru@localhost:5432/examaru_test",
)
# Make the app settings point at the test database as well.
os.environ["EXAMARU_DATABASE_URL"] = TEST_DB_URL
os.environ.setdefault("EXAMARU_SECRET_KEY", "test-secret")


@pytest.fixture(scope="session")
def engine(tmp_path_factory):
    from alembic import command
    from alembic.config import Config

    eng = create_engine(TEST_DB_URL)
    try:
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
    except OperationalError:
        pytest.skip("PostgreSQL test database not reachable")
    with eng.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    cfg = Config(os.path.join(os.path.dirname(__file__), "..", "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", TEST_DB_URL)
    command.upgrade(cfg, "head")
    yield eng
    eng.dispose()


@pytest.fixture
def db(engine):
    from examaru.models import Base

    with engine.begin() as conn:
        tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    session = Session(engine, expire_on_commit=False)
    yield session
    session.close()
