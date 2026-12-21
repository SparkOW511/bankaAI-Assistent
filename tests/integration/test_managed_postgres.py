"""Seeding works without SUPERUSER, as on Azure Database for PostgreSQL.

There the admin login is a member of `azure_pg_admin` with CREATEROLE and CREATEDB, owns
the application database and created the application roles itself (so it holds ADMIN
OPTION on them). This test recreates that situation in a scratch database and checks that
`seed-db` runs and the least-privilege split is unchanged.
"""

import psycopg
import pytest
from psycopg import sql

from data.seed import seed
from shared.db import connect, with_dbname
from shared.db.roles import APP_ROLES

ADMIN = "bank_test_managed_admin"
ADMIN_PASSWORD = "managed_admin_local"
DBNAME = "banka_test_managed"


@pytest.fixture
def managed_admin_url(test_settings):
    def run(statements):
        with psycopg.connect(test_settings.database_url, autocommit=True) as su:
            for stmt in statements:
                su.execute(stmt)

    drop = [
        sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(DBNAME)),
        *[
            sql.SQL("REVOKE {} FROM {} CASCADE").format(sql.Identifier(r), sql.Identifier(ADMIN))
            for r in APP_ROLES
        ],
        sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(ADMIN)),
    ]
    with psycopg.connect(test_settings.database_url, autocommit=True) as su:
        if su.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ADMIN,)).fetchone():
            run(drop)
    run(
        [
            sql.SQL("CREATE ROLE {} LOGIN CREATEROLE CREATEDB PASSWORD {}").format(
                sql.Identifier(ADMIN), sql.Literal(ADMIN_PASSWORD)
            ),
            sql.SQL("CREATE DATABASE {} OWNER {}").format(
                sql.Identifier(DBNAME), sql.Identifier(ADMIN)
            ),
            # The roles already exist in this cluster (created by the local superuser).
            # On Azure the admin created them, which gives it exactly this option.
            *[
                sql.SQL("GRANT {} TO {} WITH ADMIN TRUE, INHERIT FALSE, SET FALSE").format(
                    sql.Identifier(r), sql.Identifier(ADMIN)
                )
                for r in APP_ROLES
            ],
        ]
    )
    url = psycopg.conninfo.make_conninfo(
        with_dbname(test_settings.database_url, DBNAME), user=ADMIN, password=ADMIN_PASSWORD
    )
    yield url
    run(drop)


def test_seed_runs_as_non_superuser_admin(managed_admin_url, test_settings):
    with psycopg.connect(managed_admin_url) as c:
        assert not c.execute(
            "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
        ).fetchone()[0]

    counts = seed(managed_admin_url)
    assert counts["transactions"] > 0

    def as_role(url: str):
        return connect(with_dbname(url, DBNAME))

    with as_role(test_settings.mcp_reader_database_url) as reader:
        assert reader.execute("SELECT count(*) AS n FROM accounts").fetchone()["n"] > 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            reader.execute("INSERT INTO audit_log (actor, action) VALUES ('x', 'x')")
        reader.rollback()

    with as_role(test_settings.mcp_writer_database_url) as writer:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            writer.execute("UPDATE payment_drafts SET decided_by = 'x'")
        writer.rollback()

    with as_role(test_settings.agent_state_database_url) as agent:
        owner = agent.execute(
            "SELECT nspowner::regrole::text AS o FROM pg_namespace WHERE nspname = 'agent'"
        ).fetchone()["o"]
        assert owner == "bank_agent"
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            agent.execute("SELECT 1 FROM bank.accounts")
        agent.rollback()

    with psycopg.connect(managed_admin_url) as c:
        flags = c.execute(
            "SELECT bool_or(rolsuper), bool_or(rolcreaterole), bool_or(rolcreatedb),"
            " bool_or(rolinherit) FROM pg_roles WHERE rolname = ANY(%s)",
            (list(APP_ROLES),),
        ).fetchone()
        assert flags == (False, False, False, False)
