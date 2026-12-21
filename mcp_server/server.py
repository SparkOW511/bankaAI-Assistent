"""FastMCP server exposing banking tools to agents.

Run:
    uv run banka-mcp                                   # stdio (spawned by an agent)
    uv run banka-mcp --transport streamable-http       # http://127.0.0.1:8000/mcp
                                                       # (needs MCP_AUTH_TOKEN, see http.py)

Tool surface, split by privilege:
    read  (bank_mcp_reader, readOnlyHint=True)  list_accounts, get_transactions,
          get_spending_summary, find_payee, get_exchange_rate, get_fuel_price_forecast
    write (bank_mcp_writer, readOnlyHint=False) create_payment_draft, execute_payment
There is intentionally no approve/reject tool: approval is a human action (shared.payments).
"""

import argparse
import logging
import sys
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import httpx
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool
from pydantic import Field

from mcp_server import fuel
from mcp_server.models import (
    AccountList,
    Category,
    ExchangeRate,
    FuelPriceForecast,
    GroupBy,
    PayeeSearch,
    PaymentDraft,
    PaymentExecution,
    SpendingSummary,
    TransactionList,
)
from mcp_server.periods import PERIOD_HELP
from mcp_server.tools import banking, payments
from mcp_server.tools.fx import EcbRateProvider
from shared.config import Settings, get_settings
from shared.db import CONNECT_KWARGS
from shared.errors import BankError

log = logging.getLogger("mcp_server")

INSTRUCTIONS = """\
Banking tools for a single retail customer. Amounts are EUR decimals; transaction amounts
are signed (negative = outgoing). Call list_accounts first to learn account ids.
Payments are two-step: create_payment_draft only proposes a payment. The customer must
approve the draft outside of this server before execute_payment will succeed; executing
an unapproved draft is always refused."""

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
READ_ONLY_EXTERNAL = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
WRITE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
)
MOVES_MONEY = ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
)
READ_TOOLS = frozenset(
    {
        "list_accounts",
        "get_transactions",
        "get_spending_summary",
        "find_payee",
        "get_exchange_rate",
        "get_fuel_price_forecast",
    }
)
WRITE_TOOLS = frozenset({"create_payment_draft", "execute_payment"})


@dataclass
class AppContext:
    settings: Settings
    reader: AsyncConnectionPool
    writer: AsyncConnectionPool
    fx: EcbRateProvider
    forecaster: fuel.FuelPriceForecaster

    def today(self) -> date:
        return self.settings.reference_date or datetime.now().astimezone().date()


def _pool(url: str, name: str) -> AsyncConnectionPool:
    return AsyncConnectionPool(
        url,
        name=name,
        min_size=1,
        max_size=5,
        open=False,
        kwargs={**CONNECT_KWARGS, "autocommit": True},
    )


@asynccontextmanager
async def open_app_context(settings: Settings) -> AsyncIterator[AppContext]:
    """Database pools and HTTP client for the tools; opened once per server process."""
    reader = _pool(settings.mcp_reader_database_url, "reader")
    writer = _pool(settings.mcp_writer_database_url, "writer")
    try:
        # Fail fast at startup if the database or a role is misconfigured.
        await reader.open(wait=True, timeout=10)
        await writer.open(wait=True, timeout=10)
        async with httpx.AsyncClient() as http:
            yield AppContext(
                settings=settings,
                reader=reader,
                writer=writer,
                fx=EcbRateProvider(http, settings.ecb_rates_url, settings.ecb_cache_ttl_seconds),
                forecaster=fuel.load_forecaster(settings.fuel_forecaster),
            )
    finally:
        await writer.close()
        await reader.close()


def build_server(
    settings: Settings | None = None,
    *,
    context: Callable[[], AppContext] | None = None,
    **fastmcp_options,
) -> FastMCP:
    """The FastMCP server. By default each MCP session opens its own resources (stdio has
    exactly one session). `context` supplies resources owned by the caller instead, which
    the stateless HTTP server needs: there, every request is a new session."""
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(_: FastMCP) -> AsyncIterator[AppContext]:
        if context is not None:
            yield context()
            return
        async with open_app_context(settings) as app:
            yield app

    mcp = FastMCP("banka", instructions=INSTRUCTIONS, lifespan=lifespan, **fastmcp_options)
    _register_tools(mcp)
    return mcp


def _app(ctx: Context) -> AppContext:
    return ctx.request_context.lifespan_context


@contextmanager
def _tool_errors(tool: str) -> Iterator[None]:
    """Expose domain errors verbatim; hide everything else behind a generic message."""
    try:
        yield
    except BankError as exc:
        raise ToolError(str(exc)) from None
    except Exception:
        log.exception("unexpected error in tool %s", tool)
        raise ToolError("internal error; the incident has been logged") from None


@asynccontextmanager
async def _read(ctx: Context) -> AsyncIterator[AsyncConnection]:
    async with _app(ctx).reader.connection() as conn:
        yield conn


AccountId = Annotated[str, Field(description="Account id from list_accounts, e.g. 'acc_main'")]


def _register_tools(mcp: FastMCP) -> None:
    # ---------------------------------------------------------------- read tools
    @mcp.tool(annotations=READ_ONLY)
    async def list_accounts(ctx: Context) -> AccountList:
        """List the customer's accounts with id, IBAN, name and current balance."""
        with _tool_errors("list_accounts"):
            async with _read(ctx) as conn:
                return await banking.list_accounts(conn)

    @mcp.tool(annotations=READ_ONLY)
    async def get_transactions(
        account_id: AccountId,
        date_from: Annotated[date, Field(description="Inclusive start date (YYYY-MM-DD)")],
        date_to: Annotated[date, Field(description="Inclusive end date (YYYY-MM-DD)")],
        ctx: Context,
        category: Category | None = None,
        limit: Annotated[int, Field(ge=1, le=banking.MAX_TRANSACTIONS)] = 200,
    ) -> TransactionList:
        """List booked transactions for an account in a date range (max 366 days), newest
        first. `count` and `total_amount` always cover all matches, even when truncated."""
        with _tool_errors("get_transactions"):
            async with _read(ctx) as conn:
                return await banking.get_transactions(
                    conn, account_id, date_from, date_to, category, limit
                )

    @mcp.tool(annotations=READ_ONLY)
    async def get_spending_summary(
        account_id: AccountId,
        period: Annotated[str, Field(description=f"Reporting period, {PERIOD_HELP}")],
        group_by: GroupBy,
        ctx: Context,
    ) -> SpendingSummary:
        """Aggregate spending and income for an account over a period, grouped by category,
        month or counterparty. Spending totals are positive numbers."""
        with _tool_errors("get_spending_summary"):
            async with _read(ctx) as conn:
                return await banking.get_spending_summary(
                    conn, account_id, period, group_by, _app(ctx).today()
                )

    @mcp.tool(annotations=READ_ONLY)
    async def find_payee(
        ctx: Context,
        name: Annotated[
            str | None, Field(description="Full or partial payee name, accents optional")
        ] = None,
        category: Annotated[
            Category | None,
            Field(
                description="Category of past payments to this payee, e.g. 'rent' (landlord), "
                "'transfers' (friends, family), 'subscriptions' (telecom, gym)"
            ),
        ] = None,
    ) -> PayeeSearch:
        """Find past payees (people/companies with an IBAN) by name and/or by the category
        of past payments. With only a category, the most frequently paid come first.
        Results include how often and how much they were last paid."""
        with _tool_errors("find_payee"):
            async with _read(ctx) as conn:
                return await banking.find_payee(conn, name, category)

    @mcp.tool(annotations=READ_ONLY_EXTERNAL)
    async def get_exchange_rate(
        currency: Annotated[str, Field(description="ISO 4217 code, e.g. USD, CHF, GBP")],
        ctx: Context,
    ) -> ExchangeRate:
        """Latest ECB euro reference rate: units of `currency` per 1 EUR."""
        with _tool_errors("get_exchange_rate"):
            return await _app(ctx).fx.get_rate(currency)

    @mcp.tool(annotations=READ_ONLY)
    async def get_fuel_price_forecast(
        ctx: Context,
        days: Annotated[int, Field(ge=1, le=fuel.MAX_HORIZON_DAYS)] = 7,
    ) -> FuelPriceForecast:
        """Latest Slovenian fuel prices and a forecast `days` ahead (forecast model in
        development: currently returns latest data only, see `note`)."""
        with _tool_errors("get_fuel_price_forecast"):
            return _app(ctx).forecaster.forecast(fuel.validate_horizon(days))

    # --------------------------------------------------------------- write tools
    @mcp.tool(annotations=WRITE)
    async def create_payment_draft(
        from_account: AccountId,
        to_iban: Annotated[str, Field(description="Recipient IBAN")],
        amount: Annotated[Decimal, Field(gt=0, description="Amount in EUR, max 2 decimals")],
        purpose: Annotated[str, Field(max_length=140, description="Payment reference")],
        ctx: Context,
    ) -> PaymentDraft:
        """Create a payment DRAFT. This does not move money: the customer must approve the
        draft before it can be executed."""
        app = _app(ctx)
        with _tool_errors("create_payment_draft"):
            async with app.writer.connection() as conn:
                return await payments.create_payment_draft(
                    conn, from_account, to_iban, amount, purpose,
                    max_amount=app.settings.max_payment_amount,
                )  # fmt: skip

    @mcp.tool(annotations=MOVES_MONEY)
    async def execute_payment(draft_id: UUID, ctx: Context) -> PaymentExecution:
        """Execute a payment draft that the customer has APPROVED. Any draft that is not
        in status 'approved' is refused by the server."""
        with _tool_errors("execute_payment"):
            async with _app(ctx).writer.connection() as conn:
                return await payments.execute_payment(conn, draft_id)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="banka MCP server")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)

    # stdout is the protocol channel for stdio: logs must go to stderr.
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")  # fmt: skip
    if args.transport == "stdio":
        build_server().run(transport="stdio")
        return

    import uvicorn

    from mcp_server.http import build_http_app

    uvicorn.run(build_http_app(get_settings()), host=args.host, port=args.port,
                proxy_headers=False, server_header=False, log_level="info")  # fmt: skip


if __name__ == "__main__":
    main()
