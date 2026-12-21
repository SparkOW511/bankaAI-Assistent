import psycopg
import pytest

from data.generator import DEFAULT_AS_OF
from data.seed import seed
from shared.config import get_settings
from shared.db import connect

AS_OF = DEFAULT_AS_OF


def pytest_collection_modifyitems(items):
    for item in items:
        if "tests/integration" in str(item.path):
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def test_db_url() -> str:
    url = get_settings().test_database_url
    try:
        psycopg.connect(url, connect_timeout=2).close()
    except psycopg.OperationalError:
        pytest.skip("test database not reachable; run `docker compose up -d --wait`")
    return url


@pytest.fixture(scope="session")
def seeded_db(test_db_url) -> dict:
    return seed(test_db_url, seed=42, as_of=AS_OF)


@pytest.fixture
def conn(seeded_db, test_db_url):
    """A connection whose changes are rolled back after each test."""
    with connect(test_db_url) as c:
        yield c
        c.rollback()
