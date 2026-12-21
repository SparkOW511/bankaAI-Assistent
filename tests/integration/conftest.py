import json

import psycopg
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from data.generator import DEFAULT_AS_OF
from data.seed import seed
from mcp_server.server import build_server
from shared.config import Settings, get_settings
from shared.db import connect, connect_async

AS_OF = DEFAULT_AS_OF


def pytest_collection_modifyitems(items):
    for item in items:
        if "tests/integration" in str(item.path):
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def test_settings() -> Settings:
    """All connection URLs (admin + app roles) pointed at the test database."""
    settings = get_settings().for_database(get_settings().test_database_name)
    # Tests never send traces to a real Langfuse project; tracing tests inject their own.
    settings = settings.model_copy(
        update={"langfuse_public_key": None, "langfuse_secret_key": None}
    )
    try:
        psycopg.connect(settings.database_url, connect_timeout=2).close()
    except psycopg.OperationalError:
        pytest.skip("test database not reachable; run `docker compose up -d --wait`")
    return settings


@pytest.fixture(scope="session")
def test_db_url(test_settings) -> str:
    return test_settings.database_url


@pytest.fixture(scope="session")
def seeded_db(test_db_url) -> dict:
    return seed(test_db_url, seed=42, as_of=AS_OF)


@pytest.fixture
def fresh_db(seeded_db, test_db_url):
    """For tests that commit changes: restore the pristine seed afterwards."""
    yield
    seed(test_db_url, seed=42, as_of=AS_OF)


@pytest.fixture
def conn(seeded_db, test_db_url):
    """Admin connection whose changes are rolled back after each test."""
    with connect(test_db_url) as c:
        yield c
        c.rollback()


@pytest.fixture
def admin(seeded_db, test_db_url):
    """Autocommit admin connection, for inspecting state written by other roles."""
    with connect(test_db_url, autocommit=True) as c:
        yield c


@pytest.fixture
async def approver(seeded_db, test_settings):
    conn = await connect_async(test_settings.approver_database_url, autocommit=True)
    try:
        yield conn
    finally:
        await conn.close()


@pytest.fixture
async def mcp(seeded_db, test_settings):
    async with create_connected_server_and_client_session(build_server(test_settings)) as client:
        yield client


class ToolFailed(Exception):
    pass


class ToolCaller:
    """Call a tool and return its structured content; `.error()` expects isError."""

    def __init__(self, client) -> None:
        self.client = client

    async def __call__(self, name: str, /, **args):
        result = await self.client.call_tool(name, args)
        if result.isError:
            raise ToolFailed(result.content[0].text)
        return result.structuredContent

    async def error(self, name: str, /, **args) -> str:
        result = await self.client.call_tool(name, args)
        assert result.isError, (
            f"{name} unexpectedly succeeded: {json.dumps(result.structuredContent)}"
        )
        return result.content[0].text


@pytest.fixture
def call(mcp) -> ToolCaller:
    return ToolCaller(mcp)


# ------------------------------------------------------------- assistant fixtures
@pytest.fixture
def landlord(admin):
    return admin.execute(
        "SELECT name, iban FROM counterparties WHERE default_category = 'rent'"
    ).fetchone()


@pytest.fixture
def real_pii(admin) -> dict[str, list[str]]:
    """Every IBAN and person name in the database: none may ever reach the model."""
    ibans = [r["iban"] for r in admin.execute(
        "SELECT iban FROM accounts UNION SELECT iban FROM counterparties WHERE iban IS NOT NULL"
    ).fetchall()]  # fmt: skip
    names = [r["name"] for r in admin.execute(
        "SELECT owner_name AS name FROM accounts UNION SELECT name FROM counterparties"
        " WHERE NOT is_merchant AND name NOT LIKE '%% d.o.o.' AND name NOT LIKE '%% d.d.'"
    ).fetchall()]  # fmt: skip
    return {"ibans": ibans, "names": names}
