"""Read tools exercised end to end through an in-memory MCP client session."""

from datetime import date
from decimal import Decimal

import pytest

from data.generator import generate
from mcp_server.server import READ_TOOLS, WRITE_TOOLS
from tests.integration.conftest import AS_OF

pytestmark = pytest.mark.anyio


def sql_one(conn, query, params=()):
    return conn.execute(query, params).fetchone()


async def test_tool_surface_and_annotations(mcp):
    tools = {t.name: t for t in (await mcp.list_tools()).tools}
    assert set(tools) == READ_TOOLS | WRITE_TOOLS
    # The LLM-facing surface must never offer a way to approve a payment.
    assert not any("approve" in name or "reject" in name for name in tools)
    for name in READ_TOOLS:
        assert tools[name].annotations.readOnlyHint is True, name
    for name in WRITE_TOOLS:
        assert tools[name].annotations.readOnlyHint is False, name
    assert tools["execute_payment"].annotations.destructiveHint is True
    assert tools["get_transactions"].outputSchema is not None


async def test_list_accounts_balances(call):
    ds = generate(seed=42, as_of=AS_OF)
    accounts = {a["id"]: a for a in (await call("list_accounts"))["accounts"]}
    for acc in ds.accounts:
        expected = acc.opening_balance + sum(
            (t.amount for t in ds.transactions if t.account_id == acc.id), Decimal(0)
        )
        assert Decimal(accounts[acc.id]["balance"]) == expected
        assert accounts[acc.id]["iban"] == acc.iban


async def test_get_transactions_matches_database(call, conn):
    result = await call(
        "get_transactions", account_id="acc_main", date_from="2026-11-01", date_to="2026-11-30"
    )
    expected = sql_one(
        conn,
        "SELECT count(*) AS n, sum(amount) AS total FROM transactions WHERE account_id='acc_main'"
        " AND (booked_at AT TIME ZONE 'Europe/Ljubljana')::date"
        " BETWEEN '2026-11-01' AND '2026-11-30'",
    )
    assert result["count"] == expected["n"] == len(result["transactions"])
    assert Decimal(result["total_amount"]) == expected["total"]
    assert result["truncated"] is False
    dates = [t["booked_at"] for t in result["transactions"]]
    assert dates == sorted(dates, reverse=True)


async def test_get_transactions_category_filter_and_truncation(call):
    result = await call(
        "get_transactions",
        account_id="acc_main",
        date_from="2026-09-22",
        date_to="2026-12-20",
        category="groceries",
        limit=5,
    )
    assert len(result["transactions"]) == 5
    assert result["truncated"] is True and result["count"] > 5
    assert {t["category"] for t in result["transactions"]} == {"groceries"}


async def test_get_transactions_validation(call):
    msg = await call.error(
        "get_transactions", account_id="acc_nope", date_from="2026-11-01", date_to="2026-11-30"
    )
    assert "unknown account_id" in msg
    msg = await call.error(
        "get_transactions", account_id="acc_main", date_from="2026-12-01", date_to="2026-11-01"
    )
    assert "date_from must be on or before date_to" in msg


async def test_spending_summary_by_category_matches_database(call, conn):
    result = await call(
        "get_spending_summary", account_id="acc_main", period="last_month", group_by="category"
    )
    assert (result["date_from"], result["date_to"]) == ("2026-11-01", "2026-11-30")
    expected = sql_one(
        conn,
        "SELECT sum(-amount) FILTER (WHERE amount < 0) AS spent,"
        " sum(amount) FILTER (WHERE amount > 0) AS income FROM transactions"
        " WHERE account_id='acc_main' AND (booked_at AT TIME ZONE 'Europe/Ljubljana')::date"
        " BETWEEN '2026-11-01' AND '2026-11-30'",
    )
    assert Decimal(result["total_spent"]) == expected["spent"]
    assert Decimal(result["total_income"]) == expected["income"]
    groups = {g["key"]: g for g in result["groups"]}
    assert Decimal(groups["rent"]["total_spent"]) == Decimal("650.00")
    assert sum(Decimal(g["total_spent"]) for g in result["groups"]) == expected["spent"]


async def test_spending_summary_by_month_uses_reference_date(call):
    result = await call(
        "get_spending_summary", account_id="acc_main", period="last_90_days", group_by="month"
    )
    assert result["date_to"] == str(AS_OF)
    assert [g["key"] for g in result["groups"]] and all(
        g["key"] in {"2026-09", "2026-10", "2026-11", "2026-12"} for g in result["groups"]
    )


async def test_spending_summary_rejects_bad_period(call):
    msg = await call.error(
        "get_spending_summary", account_id="acc_main", period="since forever", group_by="month"
    )
    assert "unsupported period" in msg


async def test_find_payee_is_accent_and_case_insensitive(call, conn):
    landlord = sql_one(
        conn, "SELECT name, iban FROM counterparties WHERE default_category = 'rent'"
    )
    surname = landlord["name"].split()[-1]
    ascii_query = (
        surname.lower().replace("č", "c").replace("š", "s").replace("ž", "z").replace("ć", "c")
    )
    result = await call("find_payee", name=ascii_query)
    assert result["matches"], f"no match for {ascii_query!r}"
    assert result["matches"][0]["iban"] == landlord["iban"]
    assert result["matches"][0]["times_paid"] == 3
    assert Decimal(result["matches"][0]["last_amount"]) == Decimal("650.00")


async def test_find_payee_excludes_card_merchants_without_iban(call):
    assert (await call("find_payee", name="Mercator"))["matches"] == []


async def test_find_payee_handles_like_wildcards(call):
    assert (await call("find_payee", name="%%"))["matches"] == []


async def test_fuel_forecast_stub(call):
    result = await call("get_fuel_price_forecast", days=14)
    assert result["horizon_days"] == 14
    assert result["forecast"] is None
    assert "forecast model in development" in result["note"].lower()


async def test_reference_date_is_configurable(test_settings):
    from mcp.shared.memory import create_connected_server_and_client_session

    from mcp_server.server import build_server

    settings = test_settings.model_copy(update={"reference_date": date(2026, 11, 15)})
    async with create_connected_server_and_client_session(build_server(settings)) as client:
        result = await client.call_tool(
            "get_spending_summary",
            {"account_id": "acc_main", "period": "this_month", "group_by": "category"},
        )
    assert result.structuredContent["date_to"] == "2026-11-15"


# --- regressions from real-model conversations ------------------------------------------
async def test_timestamps_are_local_time_with_offset(call, conn):
    """Found live: UTC timestamps were presented to the customer as local time (1h off)."""
    result = await call(
        "get_transactions", account_id="acc_main", date_from="2026-12-20", date_to="2026-12-20"
    )
    first = result["transactions"][0]
    assert first["booked_at"].endswith("+01:00")
    local = conn.execute(
        "SELECT to_char(booked_at AT TIME ZONE 'Europe/Ljubljana', 'HH24:MI') AS t"
        " FROM transactions WHERE id = %s",
        (first["id"],),
    ).fetchone()["t"]
    assert first["booked_at"][11:16] == local


async def test_find_payee_by_category_finds_landlord(call, conn):
    """Found live: 'pay my landlord' could not be resolved by name."""
    landlord = sql_one(conn, "SELECT iban FROM counterparties WHERE default_category = 'rent'")
    result = await call("find_payee", category="rent")
    assert [m["iban"] for m in result["matches"]] == [landlord["iban"]]
    assert Decimal(result["matches"][0]["last_amount"]) == Decimal("650.00")


async def test_find_payee_by_category_orders_by_frequency(call, conn):
    """Found live: 'the friend I pay most often'."""
    top = sql_one(
        conn,
        "SELECT c.iban, count(*) AS n FROM transactions t JOIN counterparties c"
        " ON c.id = t.counterparty_id WHERE t.category = 'transfers'"
        " GROUP BY c.iban ORDER BY n DESC LIMIT 1",
    )
    result = await call("find_payee", category="transfers")
    assert result["matches"][0]["iban"] == top["iban"]
    assert result["matches"][0]["times_paid"] == top["n"]
    counts = [m["times_paid"] for m in result["matches"]]
    assert counts == sorted(counts, reverse=True)


async def test_find_payee_requires_name_or_category(call):
    assert "provide a name, a category" in await call.error("find_payee")
