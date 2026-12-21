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

## LLM providers

The model is chosen in `.env` with `LLM_PROVIDER`; no code changes are needed.

| `LLM_PROVIDER` | Settings | Client |
|----------------|----------|--------|
| `azure_openai` (default) | `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_DEPLOYMENT`, `AZURE_OPENAI_API_VERSION` empty | Azure OpenAI **v1 endpoint** (`https://<resource>.openai.azure.com/openai/v1/`), OpenAI-compatible, no api-version |
| `azure_openai` | same, with `AZURE_OPENAI_API_VERSION` set | classic Azure OpenAI API (`AzureChatOpenAI`) |
| `openai` | `OPENAI_API_KEY`, `OPENAI_MODEL` | OpenAI API |

The demo and the eval results in this repo were produced with **OpenAI (`gpt-5.4-mini`)**,
because the Azure subscription available to the author (student plan) has no model quota.
The Azure paths are covered by unit tests of the client factory but have not been run
against a live Azure deployment.

## MCP server

> **Why `mcp` is pinned to `<2`:** `langchain-mcp-adapters` (0.3.x, used by the agent)
> declares `mcp<2.0.0`, while the MCP Python SDK has moved on to 2.x. Server and agent share
> one uv project, so the server uses the latest 1.x line (1.30), which is the SDK's
> maintained v1 branch. Upgrade both together once the adapters support mcp 2.x.

```bash
uv run banka-mcp                               # stdio (spawned by an agent)
uv run banka-mcp --transport streamable-http   # http://127.0.0.1:8000/mcp
uv run mcp dev mcp_server/server.py            # MCP Inspector
```

| Tool                      | Access | DB role           | Notes |
|---------------------------|--------|-------------------|-------|
| `list_accounts`           | read   | `bank_mcp_reader` | ids, IBANs, balances |
| `get_transactions`        | read   | `bank_mcp_reader` | date range ≤ 366 days, optional category |
| `get_spending_summary`    | read   | `bank_mcp_reader` | `this_month`, `last_month`, `last_N_days`, `YYYY-MM`, `YYYY`, ranges; by category / month / counterparty |
| `find_payee`              | read   | `bank_mcp_reader` | accent-insensitive fuzzy match over past payees with an IBAN |
| `get_exchange_rate`       | read   | (none)            | ECB daily reference rates, cached, stale fallback |
| `get_fuel_price_forecast` | read   | (none)            | stub behind the `FuelPriceForecaster` protocol (`FUEL_FORECASTER`) |
| `create_payment_draft`    | write  | `bank_mcp_writer` | validates IBAN checksum, amount limit, purpose; moves no money |
| `execute_payment`         | write  | `bank_mcp_writer` | refuses anything not `approved`; balance check; audited |

There is deliberately **no approve/reject tool**. Approval is a human action
(`shared/payments.py`) that runs as `bank_approver`. The refusal to execute an
unapproved draft is enforced by three independent layers:

1. `execute_payment` checks the status under `SELECT ... FOR UPDATE`.
2. A Postgres trigger only allows `approved -> executed`.
3. Separation of duties in the database: the writer role cannot set `approved`, and the
   approver role cannot set `executed` or book transactions.

Every payment action, including refused attempts, is written to the append-only
`bank.audit_log`.

## Known limitations

- **PII name list is loaded once, at agent start-up.** Person names used for masking are
  read from the database when the assistant starts. A payee added while it is running is
  not masked by name until the assistant is restarted. IBANs, e-mails and phone numbers are
  regex-based and are not affected.
- Single customer, no authentication. See [ARCHITECTURE.md](ARCHITECTURE.md#known-weaknesses).
