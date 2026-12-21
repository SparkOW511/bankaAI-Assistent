"""Read-only banking tools. Executed with the `bank_mcp_reader` role (SELECT only)."""

from datetime import date
from decimal import Decimal

from psycopg import AsyncConnection

from mcp_server.models import (
    Account,
    AccountList,
    Category,
    GroupBy,
    Payee,
    PayeeSearch,
    SpendingSummary,
    SummaryGroup,
    TransactionItem,
    TransactionList,
)
from mcp_server.periods import parse_period, validate_range
from shared.errors import NotFoundError, ValidationError

LOCAL_TZ = "Europe/Ljubljana"
MAX_TRANSACTIONS = 500
# Bookings are filtered by their local (Ljubljana) calendar date, not UTC.
LOCAL_DATE = f"(t.booked_at AT TIME ZONE '{LOCAL_TZ}')::date"


async def _ensure_account(conn: AsyncConnection, account_id: str) -> None:
    cur = await conn.execute("SELECT 1 FROM accounts WHERE id = %s", (account_id,))
    if await cur.fetchone() is None:
        raise NotFoundError(f"unknown account_id {account_id!r}; call list_accounts first")


async def list_accounts(conn: AsyncConnection) -> AccountList:
    cur = await conn.execute(
        """
        SELECT a.id, a.iban, a.name, a.currency, b.balance
        FROM accounts a JOIN account_balances b ON b.account_id = a.id
        ORDER BY a.id
        """
    )
    return AccountList(accounts=[Account(**r) for r in await cur.fetchall()])


async def get_transactions(
    conn: AsyncConnection,
    account_id: str,
    date_from: date,
    date_to: date,
    category: Category | None = None,
    limit: int = 200,
) -> TransactionList:
    validate_range(date_from, date_to)
    if not 1 <= limit <= MAX_TRANSACTIONS:
        raise ValidationError(f"limit must be between 1 and {MAX_TRANSACTIONS}")
    await _ensure_account(conn, account_id)

    where = f"t.account_id = %(acc)s AND {LOCAL_DATE} BETWEEN %(from)s AND %(to)s"
    params: dict = {"acc": account_id, "from": date_from, "to": date_to, "limit": limit}
    if category:
        where += " AND t.category = %(cat)s"
        params["cat"] = category

    cur = await conn.execute(
        f"SELECT count(*) AS n, COALESCE(sum(t.amount), 0) AS total FROM transactions t "  # noqa: S608
        f"WHERE {where}",
        params,
    )
    agg = await cur.fetchone()
    cur = await conn.execute(
        f"""
        SELECT t.id, t.booked_at, t.amount, t.currency, t.category::text AS category,
               t.channel::text AS channel, t.description,
               c.name AS counterparty_name, c.iban AS counterparty_iban
        FROM transactions t LEFT JOIN counterparties c ON c.id = t.counterparty_id
        WHERE {where}
        ORDER BY t.booked_at DESC, t.id DESC
        LIMIT %(limit)s
        """,  # noqa: S608 - only fixed SQL fragments are interpolated; values are bound
        params,
    )
    rows = await cur.fetchall()
    return TransactionList(
        account_id=account_id,
        date_from=date_from,
        date_to=date_to,
        category=category,
        count=agg["n"],
        total_amount=agg["total"],
        truncated=agg["n"] > len(rows),
        transactions=[TransactionItem(**r) for r in rows],
    )


_GROUP_EXPR: dict[str, str] = {
    "category": "t.category::text",
    "month": f"to_char({LOCAL_DATE}, 'YYYY-MM')",
    "counterparty": "COALESCE(c.name, t.description)",
}


async def get_spending_summary(
    conn: AsyncConnection, account_id: str, period: str, group_by: GroupBy, today: date
) -> SpendingSummary:
    if group_by not in _GROUP_EXPR:
        raise ValidationError(f"group_by must be one of {sorted(_GROUP_EXPR)}")
    date_from, date_to = parse_period(period, today)
    await _ensure_account(conn, account_id)

    cur = await conn.execute(
        f"""
        SELECT {_GROUP_EXPR[group_by]} AS key,
               COALESCE(sum(-t.amount) FILTER (WHERE t.amount < 0), 0) AS total_spent,
               COALESCE(sum(t.amount) FILTER (WHERE t.amount > 0), 0) AS total_income,
               count(*) AS transaction_count
        FROM transactions t LEFT JOIN counterparties c ON c.id = t.counterparty_id
        WHERE t.account_id = %(acc)s AND {LOCAL_DATE} BETWEEN %(from)s AND %(to)s
        GROUP BY 1
        ORDER BY total_spent DESC, total_income DESC, key
        """,  # noqa: S608 - group expression comes from a fixed allowlist
        {"acc": account_id, "from": date_from, "to": date_to},
    )
    groups = [SummaryGroup(**r) for r in await cur.fetchall()]
    return SpendingSummary(
        account_id=account_id,
        period=period,
        date_from=date_from,
        date_to=date_to,
        group_by=group_by,
        total_spent=sum((g.total_spent for g in groups), Decimal(0)),
        total_income=sum((g.total_income for g in groups), Decimal(0)),
        groups=groups,
    )


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def find_payee(
    conn: AsyncConnection,
    name: str | None = None,
    category: Category | None = None,
    limit: int = 5,
) -> PayeeSearch:
    """Past payees that can receive a SEPA payment (have an IBAN).

    * by `name`: fuzzy, accent-insensitive match, best match first
    * by `category`: payees of past payments in that category (e.g. 'rent' for the
      landlord, 'transfers' for friends), most frequently paid first
    * both: name match restricted to that category
    """
    query = " ".join((name or "").split())
    if not query and category is None:
        raise ValidationError("provide a name, a category, or both")
    if query and not 2 <= len(query) <= 100:
        raise ValidationError("name must be between 2 and 100 characters")

    name_filter = (
        "AND (unaccent(lower(c.name)) LIKE '%%' || unaccent(%(like)s) || '%%'"
        " OR word_similarity(q.q, unaccent(lower(c.name))) >= 0.5)"
        if query
        else ""
    )
    category_filter = "AND t.category = %(cat)s" if category else ""
    cur = await conn.execute(
        f"""
        WITH q AS (SELECT unaccent(lower(%(q)s)) AS q)
        SELECT c.name, c.iban,
               count(t.id) AS times_paid,
               max(t.booked_at) AS last_paid_at,
               (SELECT -t2.amount FROM transactions t2
                 WHERE t2.counterparty_id = c.id AND t2.amount < 0
                 ORDER BY t2.booked_at DESC LIMIT 1) AS last_amount,
               CASE WHEN %(q)s = '' THEN 1.0
                    ELSE word_similarity(q.q, unaccent(lower(c.name))) END::float AS score
        FROM counterparties c
        CROSS JOIN q
        {"JOIN" if category else "LEFT JOIN"} transactions t
            ON t.counterparty_id = c.id AND t.amount < 0 {category_filter}
        WHERE c.iban IS NOT NULL {name_filter}
        GROUP BY c.id, q.q
        ORDER BY score DESC, times_paid DESC, last_paid_at DESC NULLS LAST, c.name
        LIMIT %(limit)s
        """,  # noqa: S608 - only fixed SQL fragments are interpolated; values are bound
        {"q": query, "like": _escape_like(query.lower()), "cat": category, "limit": limit},
    )
    return PayeeSearch(query=query, matches=[Payee(**r) for r in await cur.fetchall()])
