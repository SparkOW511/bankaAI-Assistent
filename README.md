# banka-agents

A financial assistant built as a LangGraph agent on top of a dedicated MCP server,
with PII masking, human-in-the-loop payment approval enforced server-side, and evals.

> Work in progress. The full README (architecture, security decisions, eval results)
> lands in the final phase.

## Quickstart (data layer)

Requirements: Docker, [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env
docker compose up -d --wait   # Postgres 17 on localhost:5433
uv sync
uv run seed-db                # creates the `bank` schema and loads synthetic data
uv run pytest                 # unit + integration tests
```

`seed-db` is idempotent: it drops and recreates the `bank` schema on every run.
Data is reproducible by default: seed 42 and a fixed 90-day window ending 2026-12-20.
Options: `--seed N`, `--as-of YYYY-MM-DD` or `--today` to move the window,
`--database-url` to target another database.

## Data model

All tables live in the `bank` Postgres schema:

| Table            | Purpose                                                                 |
|------------------|-------------------------------------------------------------------------|
| `accounts`       | Customer accounts (Slovenian IBANs). Balance is derived via `account_balances`. |
| `counterparties` | Merchants, employer, landlord, people. Card merchants have no IBAN.     |
| `transactions`   | Signed amounts (negative = debit), category, channel (card / SEPA / direct debit). |
| `payment_drafts` | Agent-proposed payments: `draft -> approved -> executed`, or `rejected`. |

A trigger on `payment_drafts` rejects any illegal status transition (for example
`draft -> executed`) and freezes payment details once a draft is approved. This is the
last line of defense beneath the MCP server's own approval check.

All data is synthetic (Faker `sl_SI`). IBANs are structurally valid Slovenian IBANs
(real bank codes, national check digits and ISO 13616 mod-97 check digits) but do not
belong to real accounts.
