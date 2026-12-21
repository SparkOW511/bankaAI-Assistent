"""Database access helpers shared by the MCP server, agents and tooling."""

from importlib.resources import files

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

from shared.config import get_settings

SCHEMA_NAME = "bank"
BANK_TIMEZONE = "Europe/Ljubljana"
# Timestamps are returned in the bank's local time (with offset), so neither code nor the
# LLM ever has to convert from UTC.
SESSION_OPTIONS = f"-c search_path={SCHEMA_NAME},public -c TimeZone={BANK_TIMEZONE}"
CONNECT_KWARGS = {"row_factory": dict_row, "options": SESSION_OPTIONS}


def connect(url: str | None = None, *, autocommit: bool = False) -> psycopg.Connection:
    """Open a sync connection with `bank` on the search path and dict rows."""
    return psycopg.connect(url or get_settings().database_url, autocommit=autocommit,
                           **CONNECT_KWARGS)  # fmt: skip


async def connect_async(url: str, *, autocommit: bool = False) -> psycopg.AsyncConnection:
    return await psycopg.AsyncConnection.connect(url, autocommit=autocommit, **CONNECT_KWARGS)


def with_dbname(url: str, dbname: str) -> str:
    return make_conninfo(url, dbname=dbname)


def dbname_of(url: str) -> str:
    return conninfo_to_dict(url)["dbname"]


def _sql(name: str) -> str:
    return files("shared.db").joinpath(name).read_text(encoding="utf-8")


def schema_sql() -> str:
    return _sql("schema.sql")


def grants_sql() -> str:
    return _sql("grants.sql")


def reset_schema(conn: psycopg.Connection) -> None:
    """Drop and recreate the `bank` schema, roles' grants included. Destroys all data in it."""
    from shared.db.roles import ensure_roles

    ensure_roles(conn)
    with conn.cursor() as cur:
        # Agent checkpoints live in their own schema and survive re-seeding.
        cur.execute("CREATE SCHEMA IF NOT EXISTS agent AUTHORIZATION bank_agent")
        cur.execute(f"DROP SCHEMA IF EXISTS {SCHEMA_NAME} CASCADE")
        cur.execute(schema_sql())
        cur.execute(grants_sql())
