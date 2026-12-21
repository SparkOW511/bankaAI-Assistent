"""Database access helpers shared by the MCP server, agents and tooling."""

from importlib.resources import files

import psycopg
from psycopg.rows import dict_row

from shared.config import get_settings

SCHEMA_NAME = "bank"


def connect(url: str | None = None, *, autocommit: bool = False) -> psycopg.Connection:
    """Open a connection with `bank` on the search path and dict rows."""
    return psycopg.connect(
        url or get_settings().database_url,
        autocommit=autocommit,
        row_factory=dict_row,
        options=f"-c search_path={SCHEMA_NAME},public",
    )


def schema_sql() -> str:
    return files("shared.db").joinpath("schema.sql").read_text(encoding="utf-8")


def reset_schema(conn: psycopg.Connection) -> None:
    """Drop and recreate the `bank` schema. Destroys all data in it."""
    with conn.cursor() as cur:
        cur.execute(f"DROP SCHEMA IF EXISTS {SCHEMA_NAME} CASCADE")
        cur.execute(schema_sql())
