"""Payment draft rules shared by the MCP server and the human approval channel.

Approval lives here, NOT in the MCP server: the LLM-facing tool surface has no way to
approve or reject a draft. The approval UI/CLI calls these functions directly with the
`bank_approver` database role, which in turn cannot execute payments.
"""

import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection

from shared.errors import NotFoundError, PaymentRefusedError, ValidationError
from shared.iban import is_valid_iban, normalize_iban

PURPOSE_MAX_LEN = 140  # SEPA remittance information limit
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True)
class PaymentFields:
    to_iban: str
    amount: Decimal
    purpose: str


def validate_amount(amount: Decimal | int | float | str, max_amount: Decimal) -> Decimal:
    try:
        value = Decimal(str(amount))
    except (InvalidOperation, ValueError):
        raise ValidationError("amount must be a number") from None
    if not value.is_finite() or value <= 0:
        raise ValidationError("amount must be a positive number")
    if value.as_tuple().exponent < -2:  # type: ignore[operator]
        raise ValidationError("amount may have at most 2 decimal places")
    if value > max_amount:
        raise PaymentRefusedError(
            f"amount {value} EUR exceeds the per-payment limit of {max_amount} EUR"
        )
    return value.quantize(Decimal("0.01"))


def validate_iban(value: str) -> str:
    iban = normalize_iban(value)
    if not is_valid_iban(iban):
        raise ValidationError("to_iban is not a valid IBAN (checksum or format mismatch)")
    return iban


def validate_purpose(value: str) -> str:
    purpose = " ".join(value.split())
    if _CONTROL_CHARS.search(value.replace("\n", " ").replace("\t", " ")):
        raise ValidationError("purpose contains control characters")
    if not 1 <= len(purpose) <= PURPOSE_MAX_LEN:
        raise ValidationError(f"purpose must be 1-{PURPOSE_MAX_LEN} characters")
    return purpose


def validate_payment(
    to_iban: str, amount: Decimal | int | float | str, purpose: str, max_amount: Decimal
) -> PaymentFields:
    return PaymentFields(
        to_iban=validate_iban(to_iban),
        amount=validate_amount(amount, max_amount),
        purpose=validate_purpose(purpose),
    )


async def audit(
    conn: AsyncConnection,
    *,
    actor: str,
    action: str,
    outcome: str,
    draft_id: UUID | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    await conn.execute(
        "INSERT INTO audit_log (actor, action, outcome, draft_id, details)"
        " VALUES (%s, %s, %s, %s, %s::jsonb)",
        (actor, action, outcome, draft_id, json.dumps(details or {}, default=str)),
    )


# ---------------------------------------------------------------------------
# Human approval channel (bank_approver role)
# ---------------------------------------------------------------------------
async def _decide(
    conn: AsyncConnection, draft_id: UUID, decided_by: str, new_status: str, allowed: set[str]
) -> dict:
    refusal: str | None = None
    async with conn.transaction():
        cur = await conn.execute(
            "SELECT id, status FROM payment_drafts WHERE id = %s FOR UPDATE", (draft_id,)
        )
        row = await cur.fetchone()
        if row is None:
            refusal = "not found"
        elif row["status"] not in allowed:
            refusal = f"draft is {row['status']}"
        else:
            cur = await conn.execute(
                "UPDATE payment_drafts SET status = %s, decided_by = %s, decided_at = now()"
                " WHERE id = %s RETURNING id, status, decided_by, decided_at",
                (new_status, decided_by, draft_id),
            )
            result = await cur.fetchone()
            await audit(conn, actor=decided_by, action=new_status, outcome="ok", draft_id=draft_id)

    if refusal is not None:
        async with conn.transaction():
            await audit(conn, actor=decided_by, action=new_status, outcome="refused",
                        draft_id=draft_id, details={"reason": refusal})  # fmt: skip
        if refusal == "not found":
            raise NotFoundError(f"payment draft {draft_id} not found")
        verb = {"approved": "approve", "rejected": "reject"}[new_status]
        raise PaymentRefusedError(f"cannot {verb} payment draft: {refusal}")
    return result


async def approve_draft(conn: AsyncConnection, draft_id: UUID, decided_by: str) -> dict:
    return await _decide(conn, draft_id, decided_by, "approved", {"draft"})


async def reject_draft(conn: AsyncConnection, draft_id: UUID, decided_by: str) -> dict:
    return await _decide(conn, draft_id, decided_by, "rejected", {"draft", "approved"})


async def edit_draft(
    conn: AsyncConnection,
    draft_id: UUID,
    edited_by: str,
    max_amount: Decimal,
    *,
    to_iban: str | None = None,
    amount: Decimal | None = None,
    purpose: str | None = None,
) -> dict:
    """Human edit of a draft before approval. Approved drafts are immutable (DB-enforced)."""
    async with conn.transaction():
        cur = await conn.execute(
            "SELECT to_iban, amount, purpose, status FROM payment_drafts WHERE id = %s FOR UPDATE",
            (draft_id,),
        )
        row = await cur.fetchone()
        if row is None:
            raise NotFoundError(f"payment draft {draft_id} not found")
        if row["status"] != "draft":
            raise PaymentRefusedError(f"only drafts can be edited; this one is {row['status']}")
        fields = validate_payment(
            to_iban if to_iban is not None else row["to_iban"],
            amount if amount is not None else row["amount"],
            purpose if purpose is not None else row["purpose"],
            max_amount,
        )
        cur = await conn.execute(
            """
            UPDATE payment_drafts SET to_iban = %s, amount = %s, purpose = %s,
                   to_name = CASE WHEN to_iban = %s THEN to_name ELSE NULL END
            WHERE id = %s RETURNING id, to_iban, to_name, amount, purpose, status
            """,
            (fields.to_iban, fields.amount, fields.purpose, fields.to_iban, draft_id),
        )
        result = await cur.fetchone()
        before = {k: row[k] for k in ("to_iban", "amount", "purpose")}
        await audit(conn, actor=edited_by, action="edit", outcome="ok", draft_id=draft_id,
                    details={"before": before})  # fmt: skip
    return result


async def get_draft(conn: AsyncConnection, draft_id: UUID) -> dict:
    """Read a draft as stored in the database. This, never model output, is what the
    customer is shown when asked to approve."""
    cur = await conn.execute(
        """
        SELECT d.id, d.status::text AS status, d.from_account_id, a.name AS from_account_name,
               a.iban AS from_iban, d.to_iban, d.to_name, d.amount, d.currency, d.purpose,
               d.updated_at, (c.id IS NOT NULL) AS known_payee
        FROM payment_drafts d
        JOIN accounts a ON a.id = d.from_account_id
        LEFT JOIN counterparties c ON c.iban = d.to_iban
        WHERE d.id = %s
        """,
        (draft_id,),
    )
    row = await cur.fetchone()
    if row is None:
        raise NotFoundError(f"payment draft {draft_id} not found")
    return row
