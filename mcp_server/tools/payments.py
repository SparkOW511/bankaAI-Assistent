"""Payment tools. Executed with the `bank_mcp_writer` role.

The writer role can create drafts and execute *approved* drafts, but cannot approve,
reject or edit them (column-level grants + a role check in the DB trigger). The approval
check below is therefore one of three independent layers:
  1. this function refuses any draft whose status is not 'approved'
  2. the DB trigger refuses any transition to 'executed' that does not come from 'approved'
  3. the writer role is not allowed to set 'approved' in the first place
"""

from decimal import Decimal
from uuid import UUID

from psycopg import AsyncConnection

from mcp_server.models import PaymentDraft, PaymentExecution
from shared.errors import NotFoundError, PaymentRefusedError, ValidationError
from shared.payments import audit, validate_payment

AGENT_ACTOR = "agent"


async def create_payment_draft(
    conn: AsyncConnection,
    from_account: str,
    to_iban: str,
    amount: Decimal | float | str,
    purpose: str,
    *,
    max_amount: Decimal,
    actor: str = AGENT_ACTOR,
) -> PaymentDraft:
    fields = validate_payment(to_iban, amount, purpose, max_amount)

    async with conn.transaction():
        cur = await conn.execute(
            "SELECT iban, currency FROM accounts WHERE id = %s", (from_account,)
        )
        account = await cur.fetchone()
        if account is None:
            raise NotFoundError(f"unknown account_id {from_account!r}; call list_accounts first")
        if account["iban"] == fields.to_iban:
            raise ValidationError("cannot pay into the same account the payment is made from")

        # Resolve the payee name from our own records; never trust a name from the model.
        cur = await conn.execute(
            "SELECT name FROM counterparties WHERE iban = %(iban)s"
            " UNION ALL SELECT name FROM accounts WHERE iban = %(iban)s LIMIT 1",
            {"iban": fields.to_iban},
        )
        known = await cur.fetchone()

        cur = await conn.execute(
            """
            INSERT INTO payment_drafts
                (from_account_id, to_iban, to_name, amount, currency, purpose, created_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id, from_account_id, to_iban, to_name, amount, currency, purpose,
                      status::text AS status, created_at
            """,
            (
                from_account,
                fields.to_iban,
                known["name"] if known else None,
                fields.amount,
                account["currency"],
                fields.purpose,
                actor,
            ),
        )
        draft = PaymentDraft(**await cur.fetchone())
        await audit(conn, actor=actor, action="create_draft", outcome="ok", draft_id=draft.id,
                    details={"amount": draft.amount, "from_account": from_account})  # fmt: skip
    return draft


async def execute_payment(
    conn: AsyncConnection, draft_id: UUID, *, actor: str = AGENT_ACTOR
) -> PaymentExecution:
    refusal: tuple[type[Exception], str] | None = None

    async with conn.transaction():
        cur = await conn.execute(
            """
            SELECT id, from_account_id, to_iban, to_name, amount, currency, purpose,
                   status::text AS status
            FROM payment_drafts WHERE id = %s FOR UPDATE
            """,
            (draft_id,),
        )
        draft = await cur.fetchone()

        if draft is None:
            refusal = (NotFoundError, f"payment draft {draft_id} not found")
        elif draft["status"] != "approved":
            refusal = (
                PaymentRefusedError,
                f"payment draft {draft_id} is '{draft['status']}', not 'approved'. "
                "Only drafts approved by the customer can be executed.",
            )
        else:
            # Serialize executions per account so two payments cannot both pass the
            # balance check against the same funds.
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))", (draft["from_account_id"],)
            )
            cur = await conn.execute(
                "SELECT balance FROM account_balances WHERE account_id = %s",
                (draft["from_account_id"],),
            )
            balance = (await cur.fetchone())["balance"]
            if balance < draft["amount"]:
                refusal = (PaymentRefusedError, "insufficient funds for this payment")
            else:
                result = await _book(conn, draft, balance)
                await audit(conn, actor=actor, action="execute", outcome="ok", draft_id=draft_id,
                            details={"transaction_id": result.transaction_id})  # fmt: skip

    if refusal is not None:
        error_cls, message = refusal
        # Logged in its own transaction so refused attempts are always on record.
        async with conn.transaction():
            await audit(conn, actor=actor, action="execute", outcome="refused",
                        draft_id=draft_id if draft else None,
                        details={"reason": message,
                                 "status": draft["status"] if draft else None})  # fmt: skip
        raise error_cls(message)
    return result


async def _book(conn: AsyncConnection, draft: dict, balance: Decimal) -> PaymentExecution:
    cur = await conn.execute("SELECT id FROM counterparties WHERE iban = %s", (draft["to_iban"],))
    cp = await cur.fetchone()
    if cp is None:
        cur = await conn.execute(
            "INSERT INTO counterparties (name, iban, default_category) VALUES (%s, %s, 'transfers')"
            " RETURNING id",
            (draft["to_name"] or "Unknown payee", draft["to_iban"]),
        )
        cp = await cur.fetchone()

    cur = await conn.execute(
        """
        INSERT INTO transactions
            (account_id, counterparty_id, booked_at, amount, currency, category, channel,
             description)
        VALUES (%s, %s, now(), %s, %s, 'transfers', 'sepa_transfer', %s)
        RETURNING id
        """,
        (draft["from_account_id"], cp["id"], -draft["amount"], draft["currency"],
         draft["purpose"]),
    )  # fmt: skip
    tx_id = (await cur.fetchone())["id"]

    cur = await conn.execute(
        """
        UPDATE payment_drafts
        SET status = 'executed', executed_at = now(), executed_transaction_id = %s
        WHERE id = %s
        RETURNING executed_at
        """,
        (tx_id, draft["id"]),
    )
    executed_at = (await cur.fetchone())["executed_at"]
    return PaymentExecution(
        draft_id=draft["id"],
        status="executed",
        transaction_id=tx_id,
        executed_at=executed_at,
        amount=draft["amount"],
        from_account_id=draft["from_account_id"],
        to_iban=draft["to_iban"],
        new_balance=balance - draft["amount"],
    )
