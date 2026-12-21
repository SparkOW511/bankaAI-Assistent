"""Structured tool outputs. FastMCP derives the MCP output schema from these models.

Money is Decimal end to end (serialized as a string in JSON) so amounts are never rounded
through floating point.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

Category = Literal[
    "fuel", "groceries", "rent", "subscriptions", "restaurants", "transport", "income", "transfers"
]
GroupBy = Literal["category", "month", "counterparty"]
DraftStatus = Literal["draft", "approved", "rejected", "executed"]


class Account(BaseModel):
    id: str
    iban: str
    name: str
    currency: str
    balance: Decimal


class AccountList(BaseModel):
    accounts: list[Account]


class TransactionItem(BaseModel):
    id: int
    booked_at: datetime
    amount: Decimal = Field(description="Signed: negative = outgoing, positive = incoming")
    currency: str
    category: Category
    channel: Literal["card", "sepa_transfer", "direct_debit"]
    description: str
    counterparty_name: str | None
    counterparty_iban: str | None


class TransactionList(BaseModel):
    account_id: str
    date_from: date
    date_to: date
    category: Category | None
    count: int = Field(description="Number of matching transactions (may exceed returned items)")
    total_amount: Decimal = Field(description="Signed sum over all matching transactions")
    truncated: bool
    transactions: list[TransactionItem]


class SummaryGroup(BaseModel):
    key: str
    total_spent: Decimal = Field(description="Sum of outgoing amounts, as a positive number")
    total_income: Decimal
    transaction_count: int


class SpendingSummary(BaseModel):
    account_id: str
    period: str
    date_from: date
    date_to: date
    group_by: GroupBy
    total_spent: Decimal
    total_income: Decimal
    groups: list[SummaryGroup]


class ExchangeRate(BaseModel):
    base: Literal["EUR"] = "EUR"
    currency: str
    rate: Decimal = Field(description="Units of `currency` per 1 EUR")
    rate_date: date
    source: str
    stale: bool = Field(
        description="True if the ECB could not be reached and a cached value was used"
    )


class FuelPricePoint(BaseModel):
    fuel_type: str
    price_eur_per_litre: Decimal
    date: date


class FuelPriceForecast(BaseModel):
    horizon_days: int
    latest: list[FuelPricePoint]
    forecast: list[FuelPricePoint] | None
    model: str
    note: str


class Payee(BaseModel):
    name: str
    iban: str
    times_paid: int
    last_paid_at: datetime | None
    last_amount: Decimal | None
    score: float


class PayeeSearch(BaseModel):
    query: str
    matches: list[Payee]


class PaymentDraft(BaseModel):
    id: UUID
    from_account_id: str
    to_iban: str
    to_name: str | None
    amount: Decimal
    currency: str
    purpose: str
    status: DraftStatus
    created_at: datetime


class PaymentExecution(BaseModel):
    draft_id: UUID
    status: Literal["executed"]
    transaction_id: int
    executed_at: datetime
    amount: Decimal
    from_account_id: str
    to_iban: str
    new_balance: Decimal
