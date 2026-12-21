"""Create the least-privilege application roles (cluster-wide, idempotent).

Passwords come from the role connection URLs in the environment, so local dev, CI and
production each use their own secrets and nothing is hard-coded in SQL.
"""

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from shared.config import get_settings

APP_ROLES = ("bank_mcp_reader", "bank_mcp_writer", "bank_approver", "bank_agent")
# Roles are cluster-wide: two databases seeded at once (e.g. tests and evals) would race on
# ALTER ROLE ("tuple concurrently updated"). A transaction-scoped advisory lock serializes it.
_ROLES_LOCK_KEY = 0x62616E6B  # "bank"


def _role_urls() -> dict[str, str]:
    s = get_settings()
    return {
        "bank_mcp_reader": s.mcp_reader_database_url,
        "bank_mcp_writer": s.mcp_writer_database_url,
        "bank_approver": s.approver_database_url,
        "bank_agent": s.agent_state_database_url,
    }


def ensure_roles(conn: psycopg.Connection) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (_ROLES_LOCK_KEY,))
    for role, url in _role_urls().items():
        params = conninfo_to_dict(url)
        if params.get("user") != role:
            raise ValueError(f"connection URL for {role} must use user {role!r}")
        password = params.get("password")
        if not password:
            raise ValueError(f"connection URL for {role} has no password")

        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        verb = "ALTER" if exists else "CREATE"
        conn.execute(
            sql.SQL(
                "{} ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD {}"
            ).format(sql.SQL(verb), sql.Identifier(role), sql.Literal(password))
        )
