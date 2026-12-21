"""Create the least-privilege application roles (cluster-wide, idempotent).

Passwords come from the role connection URLs in the environment, so local dev, CI and
production each use their own secrets and nothing is hard-coded in SQL.

Works both as a superuser (local Docker) and as a managed-service admin without SUPERUSER
(Azure Database for PostgreSQL: `azure_pg_admin`, CREATEROLE + CREATEDB). In the second
case Postgres refuses to even restate NOSUPERUSER on ALTER, so the attribute is verified
afterwards instead, and the admin needs SET on `bank_agent` to create its schema.
"""

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import tuple_row

from shared.config import get_settings

APP_ROLES = ("bank_mcp_reader", "bank_mcp_writer", "bank_approver", "bank_agent")
# Roles are cluster-wide: two databases seeded at once (e.g. tests and evals) would race on
# ALTER ROLE ("tuple concurrently updated"). A transaction-scoped advisory lock serializes it.
_ROLES_LOCK_KEY = 0x62616E6B  # "bank"
_ATTRS = "LOGIN NOCREATEDB NOCREATEROLE NOINHERIT"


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
    is_superuser = _is_superuser(conn, None)

    for role, url in _role_urls().items():
        params = conninfo_to_dict(url)
        if params.get("user") != role:
            raise ValueError(f"connection URL for {role} must use user {role!r}")
        password = params.get("password")
        if not password:
            raise ValueError(f"connection URL for {role} has no password")

        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        if not exists:
            attrs = _ATTRS + " NOSUPERUSER"
            verb = "CREATE"
        else:
            attrs = _ATTRS + (" NOSUPERUSER" if is_superuser else "")
            verb = "ALTER"
        conn.execute(
            sql.SQL("{} ROLE {} " + attrs + " PASSWORD {}").format(
                sql.SQL(verb), sql.Identifier(role), sql.Literal(password)
            )
        )
        if _is_superuser(conn, role):
            raise RuntimeError(f"application role {role} must not be a superuser")

    if not is_superuser:
        # CREATE SCHEMA ... AUTHORIZATION bank_agent requires SET ROLE on it. INHERIT FALSE:
        # the admin does not silently gain the role's privileges.
        conn.execute("GRANT bank_agent TO CURRENT_USER WITH INHERIT FALSE, SET TRUE")


def _is_superuser(conn: psycopg.Connection, role: str | None) -> bool:
    """SUPERUSER attribute of `role`, or of the connected user when `role` is None."""
    cur = conn.cursor(row_factory=tuple_row)
    cur.execute("SELECT rolsuper FROM pg_roles WHERE rolname = coalesce(%s, current_user)", (role,))
    row = cur.fetchone()
    return bool(row and row[0])
