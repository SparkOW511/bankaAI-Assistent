"""The DB-level state machine for payment drafts (defense in depth beneath the MCP server)."""

import psycopg
import pytest

TO_IBAN = "SI56263300012039086"


def create_draft(conn, amount="25.00") -> str:
    row = conn.execute(
        "INSERT INTO payment_drafts (from_account_id, to_iban, amount, purpose)"
        " VALUES ('acc_main', %s, %s, 'Test') RETURNING id, status",
        (TO_IBAN, amount),
    ).fetchone()
    assert row["status"] == "draft"
    return row["id"]


def set_status(conn, draft_id, status):
    extra = ", executed_at = now()" if status == "executed" else ""
    conn.execute(
        f"UPDATE payment_drafts SET status = %s{extra} WHERE id = %s",  # noqa: S608
        (status, draft_id),
    )


def test_cannot_insert_draft_as_approved(conn):
    with pytest.raises(psycopg.errors.CheckViolation, match="must be created with status draft"):
        conn.execute(
            "INSERT INTO payment_drafts (from_account_id, to_iban, amount, purpose, status)"
            " VALUES ('acc_main', %s, 10, 'x', 'approved')",
            (TO_IBAN,),
        )


def test_happy_path_draft_approved_executed(conn):
    draft_id = create_draft(conn)
    set_status(conn, draft_id, "approved")
    set_status(conn, draft_id, "executed")
    status = conn.execute("SELECT status FROM payment_drafts WHERE id = %s", (draft_id,))
    assert status.fetchone()["status"] == "executed"


def test_cannot_execute_unapproved_draft(conn):
    draft_id = create_draft(conn)
    with pytest.raises(psycopg.errors.CheckViolation, match="illegal payment draft transition"):
        set_status(conn, draft_id, "executed")


@pytest.mark.parametrize(
    ("terminal", "target"),
    [
        (terminal, target)
        for terminal in ("rejected", "executed")
        for target in ("draft", "approved", "executed", "rejected")
        if terminal != target
    ],
)
def test_terminal_states_are_final(conn, terminal, target):
    draft_id = create_draft(conn)
    if terminal == "executed":
        set_status(conn, draft_id, "approved")
    set_status(conn, draft_id, terminal)
    with pytest.raises(psycopg.errors.CheckViolation):
        set_status(conn, draft_id, target)


def test_approved_draft_details_are_immutable(conn):
    draft_id = create_draft(conn)
    set_status(conn, draft_id, "approved")
    with pytest.raises(psycopg.errors.CheckViolation, match="immutable"):
        conn.execute(
            "UPDATE payment_drafts SET amount = 5000 WHERE id = %s",
            (draft_id,),
        )


def test_draft_details_editable_before_approval(conn):
    draft_id = create_draft(conn)
    conn.execute("UPDATE payment_drafts SET amount = 30 WHERE id = %s", (draft_id,))


def test_amount_must_be_positive(conn):
    with pytest.raises(psycopg.errors.CheckViolation):
        create_draft(conn, amount="-10.00")
