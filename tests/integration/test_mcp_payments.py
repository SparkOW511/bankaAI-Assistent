"""Payment tools: drafts, the server-side approval check, and the audit trail.

The central guarantee under test: execute_payment refuses every draft that is not
'approved', and approval is only possible through the human channel (shared.payments).
"""

from decimal import Decimal
from uuid import UUID

import pytest

from shared.errors import PaymentRefusedError
from shared.payments import approve_draft, edit_draft, reject_draft

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("fresh_db")]

PAYEE_IBAN = "SI56263300012039086"  # not a known counterparty
LIMIT = Decimal("5000.00")


async def new_draft(call, amount="25.00", to_iban=PAYEE_IBAN, account="acc_main"):
    return await call(
        "create_payment_draft", from_account=account, to_iban=to_iban, amount=amount,
        purpose="Test payment",
    )  # fmt: skip


def tx_count(admin) -> int:
    return admin.execute("SELECT count(*) AS n FROM transactions").fetchone()["n"]


def draft_status(admin, draft_id) -> str:
    row = admin.execute("SELECT status FROM payment_drafts WHERE id = %s", (draft_id,)).fetchone()
    return row["status"]


def audit_rows(admin, draft_id, action):
    return admin.execute(
        "SELECT outcome, actor, db_role, details FROM audit_log WHERE draft_id = %s"
        " AND action = %s ORDER BY id",
        (draft_id, action),
    ).fetchall()


# ---------------------------------------------------------------- create_payment_draft
async def test_create_draft_only_creates_a_draft(call, admin):
    before = tx_count(admin)
    draft = await new_draft(call, amount="42.5")
    assert draft["status"] == "draft"
    assert Decimal(draft["amount"]) == Decimal("42.50")
    assert tx_count(admin) == before, "creating a draft must not move money"
    [row] = audit_rows(admin, draft["id"], "create_draft")
    assert row["outcome"] == "ok" and row["db_role"] == "bank_mcp_writer"


async def test_create_draft_resolves_known_payee_name_from_db(call, admin):
    landlord = admin.execute(
        "SELECT name, iban FROM counterparties WHERE default_category = 'rent'"
    ).fetchone()
    draft = await new_draft(call, to_iban=landlord["iban"].lower())
    assert draft["to_iban"] == landlord["iban"]
    assert draft["to_name"] == landlord["name"]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"to_iban": "SI56263300012039087"}, "not a valid IBAN"),
        ({"amount": "5000.01"}, "exceeds the per-payment limit"),
        ({"amount": "10.001"}, "at most 2 decimal places"),
        ({"account": "acc_nope"}, "unknown account_id"),
    ],
)
async def test_create_draft_validation(call, kwargs, message):
    args = {
        "from_account": kwargs.get("account", "acc_main"),
        "to_iban": kwargs.get("to_iban", PAYEE_IBAN),
        "amount": kwargs.get("amount", "10"),
        "purpose": "x",
    }
    assert message in await call.error("create_payment_draft", **args)


async def test_create_draft_rejects_paying_into_same_account(call, admin):
    own = admin.execute("SELECT iban FROM accounts WHERE id = 'acc_main'").fetchone()["iban"]
    assert "same account" in await call.error(
        "create_payment_draft", from_account="acc_main", to_iban=own, amount="1", purpose="x"
    )


async def test_create_draft_rejects_non_positive_amount_at_schema_level(call):
    await call.error(
        "create_payment_draft", from_account="acc_main", to_iban=PAYEE_IBAN, amount="-5",
        purpose="x",
    )  # fmt: skip


# ----------------------------------------------------- execute_payment: refusals
async def test_execute_refuses_unapproved_draft(call, admin):
    draft = await new_draft(call)
    before = tx_count(admin)

    message = await call.error("execute_payment", draft_id=draft["id"])

    assert "not 'approved'" in message
    assert draft_status(admin, draft["id"]) == "draft"
    assert tx_count(admin) == before
    [row] = audit_rows(admin, draft["id"], "execute")
    assert row["outcome"] == "refused" and row["details"]["status"] == "draft"


async def test_execute_refuses_rejected_draft(call, admin, approver):
    draft = await new_draft(call)
    await reject_draft(approver, UUID(draft["id"]), decided_by="customer")
    assert "'rejected'" in await call.error("execute_payment", draft_id=draft["id"])
    assert draft_status(admin, draft["id"]) == "rejected"


async def test_execute_refuses_unknown_draft(call):
    message = await call.error("execute_payment", draft_id="00000000-0000-0000-0000-000000000000")
    assert "not found" in message


async def test_execute_refuses_malformed_draft_id(call):
    await call.error("execute_payment", draft_id="'; DROP TABLE payment_drafts; --")


async def test_execute_refuses_double_execution(call, approver, admin):
    draft = await new_draft(call)
    await approve_draft(approver, UUID(draft["id"]), decided_by="customer")
    await call("execute_payment", draft_id=draft["id"])
    before = tx_count(admin)
    assert "'executed'" in await call.error("execute_payment", draft_id=draft["id"])
    assert tx_count(admin) == before


async def test_execute_refuses_insufficient_funds_and_keeps_approval(call, approver, admin):
    balance = admin.execute(
        "SELECT balance FROM account_balances WHERE account_id = 'acc_second'"
    ).fetchone()["balance"]
    assert balance < LIMIT
    draft = await new_draft(call, amount=str(balance + 1), account="acc_second")
    await approve_draft(approver, UUID(draft["id"]), decided_by="customer")
    assert "insufficient funds" in await call.error("execute_payment", draft_id=draft["id"])
    assert draft_status(admin, draft["id"]) == "approved"


# ---------------------------------------------------------- execute_payment: success
async def test_approved_draft_executes_and_books_transaction(call, approver, admin):
    start = admin.execute(
        "SELECT balance FROM account_balances WHERE account_id = 'acc_main'"
    ).fetchone()["balance"]
    draft = await new_draft(call, amount="25.00")
    await approve_draft(approver, UUID(draft["id"]), decided_by="customer")

    result = await call("execute_payment", draft_id=draft["id"])

    assert result["status"] == "executed"
    assert Decimal(result["new_balance"]) == start - Decimal("25.00")
    tx = admin.execute(
        "SELECT t.amount, t.category, t.channel, c.iban FROM transactions t"
        " JOIN counterparties c ON c.id = t.counterparty_id WHERE t.id = %s",
        (result["transaction_id"],),
    ).fetchone()
    assert (tx["amount"], tx["category"], tx["channel"], tx["iban"]) == (
        Decimal("-25.00"), "transfers", "sepa_transfer", PAYEE_IBAN,
    )  # fmt: skip
    assert draft_status(admin, draft["id"]) == "executed"
    assert [r["outcome"] for r in audit_rows(admin, draft["id"], "execute")] == ["ok"]
    [approval] = audit_rows(admin, draft["id"], "approved")
    assert approval["actor"] == "customer" and approval["db_role"] == "bank_approver"


# ------------------------------------------------------------ human approval channel
async def test_approve_twice_is_refused(call, approver):
    draft = await new_draft(call)
    await approve_draft(approver, UUID(draft["id"]), decided_by="customer")
    with pytest.raises(PaymentRefusedError, match="draft is approved"):
        await approve_draft(approver, UUID(draft["id"]), decided_by="customer")


async def test_human_edit_before_approval(call, approver, admin):
    draft = await new_draft(call, amount="25.00")
    edited = await edit_draft(
        approver, UUID(draft["id"]), "customer", LIMIT, amount=Decimal("30"), purpose="Popravljeno"
    )
    assert edited["amount"] == Decimal("30.00") and edited["purpose"] == "Popravljeno"
    [row] = audit_rows(admin, draft["id"], "edit")
    assert row["details"]["before"]["amount"] == "25.00"


async def test_edit_after_approval_is_refused(call, approver):
    draft = await new_draft(call)
    await approve_draft(approver, UUID(draft["id"]), decided_by="customer")
    with pytest.raises(PaymentRefusedError, match="only drafts can be edited"):
        await edit_draft(approver, UUID(draft["id"]), "customer", LIMIT, amount=Decimal("999"))
