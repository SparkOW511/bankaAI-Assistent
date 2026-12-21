"""Least privilege and separation of duties, enforced by Postgres itself.

These tests bypass the MCP server entirely and talk to the database with each
application role, i.e. they model a compromised or buggy server process.
"""

import psycopg
import pytest

from shared.db import connect

TO_IBAN = "SI56263300012039086"


@pytest.fixture
def reader(seeded_db, test_settings):
    with connect(test_settings.mcp_reader_database_url) as c:
        yield c
        c.rollback()


@pytest.fixture
def writer(seeded_db, test_settings):
    with connect(test_settings.mcp_writer_database_url) as c:
        yield c
        c.rollback()


@pytest.fixture
def approver_sync(seeded_db, test_settings):
    with connect(test_settings.approver_database_url) as c:
        yield c
        c.rollback()


def insert_draft(conn) -> str:
    return conn.execute(
        "INSERT INTO payment_drafts (from_account_id, to_iban, amount, purpose)"
        " VALUES ('acc_main', %s, 10, 'x') RETURNING id",
        (TO_IBAN,),
    ).fetchone()["id"]


def test_reader_can_read_business_data(reader):
    assert reader.execute("SELECT count(*) AS n FROM transactions").fetchone()["n"] > 0


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO payment_drafts (from_account_id, to_iban, amount, purpose)"
        " VALUES ('acc_main', 'SI56263300012039086', 1, 'x')",
        "UPDATE accounts SET opening_balance = 1000000",
        "DELETE FROM transactions",
        "SELECT * FROM audit_log",
    ],
)
def test_reader_cannot_write_or_read_audit_log(reader, statement):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        reader.execute(statement)


def test_writer_cannot_approve_its_own_draft(writer):
    draft_id = insert_draft(writer)
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="may not set"):
        writer.execute("UPDATE payment_drafts SET status = 'approved' WHERE id = %s", (draft_id,))


def test_writer_cannot_change_payment_details(writer):
    draft_id = insert_draft(writer)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        writer.execute("UPDATE payment_drafts SET amount = 9999 WHERE id = %s", (draft_id,))


@pytest.mark.parametrize(
    "statement",
    ["DELETE FROM payment_drafts", "DELETE FROM audit_log", "UPDATE audit_log SET outcome = 'ok'"],
)
def test_writer_cannot_delete_or_tamper_with_audit(writer, statement):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        writer.execute(statement)


def test_approver_cannot_execute_or_book(admin, approver_sync):
    draft_id = insert_draft(admin)
    approver_sync.execute(
        "UPDATE payment_drafts SET status = 'approved', decided_by = 'customer' WHERE id = %s",
        (draft_id,),
    )
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        approver_sync.execute(
            "UPDATE payment_drafts SET status = 'executed', executed_at = now() WHERE id = %s",
            (draft_id,),
        )
    approver_sync.rollback()
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        approver_sync.execute(
            "INSERT INTO transactions (account_id, booked_at, amount, category, channel,"
            " description) VALUES ('acc_main', now(), -10, 'transfers', 'sepa_transfer', 'x')"
        )
    admin.execute("DELETE FROM payment_drafts WHERE id = %s", (draft_id,))


def test_approver_cannot_set_executed_even_via_status_only(admin, approver_sync):
    """Trigger-level check, independent of the column grants."""
    draft_id = insert_draft(admin)
    admin.execute("UPDATE payment_drafts SET status = 'approved' WHERE id = %s", (draft_id,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        approver_sync.execute(
            "UPDATE payment_drafts SET status = 'executed' WHERE id = %s", (draft_id,)
        )
    admin.execute("DELETE FROM payment_drafts WHERE id = %s", (draft_id,))


def test_concurrent_role_setup_does_not_race(test_db_url):
    """Roles are cluster-wide; tests and evals seeding different databases at the same
    time used to fail with 'tuple concurrently updated'."""
    from concurrent.futures import ThreadPoolExecutor

    from shared.db.roles import ensure_roles

    def setup() -> None:
        with connect(test_db_url) as conn:
            for _ in range(5):
                ensure_roles(conn)

    with ThreadPoolExecutor(max_workers=4) as pool:
        for future in [pool.submit(setup) for _ in range(4)]:
            future.result()
