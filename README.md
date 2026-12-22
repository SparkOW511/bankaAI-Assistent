# banka-agents

A banking assistant (LangGraph agent + its own MCP server) that answers questions about
your accounts and prepares payments that only you can approve, with IBANs and known
names masked before anything reaches the model.

![Demo: a spending question, a rent payment approved and a second one rejected on the card, a prompt injection refused](docs/demo.gif)

*A rendered replay of one recorded session (gpt-5.4-mini, seeded demo data), not a screen
recording: every message, answer and card value is copied verbatim from that session.
Source and how to re-render: [docs/DEMO.md](docs/DEMO.md).*

## What it does, and why it is built this way

- **Questions** about balances, spending by category or month, past payees, ECB exchange
  rates and fuel prices, in Slovenian or English.
- **Payments**: "pay my landlord the usual rent" becomes a draft in the database. You see a
  card with the payee, IBAN, amount and purpose **read from the database**, and only your
  click on Approve (*Odobri* in the Slovenian UI) lets it execute.

The design goal was that the payment controls hold **even if the model misbehaves**, and
that PII is masked in code rather than left to the model:

| Property | Enforced by |
|----------|-------------|
| No payment without human approval | the model is never given `execute_payment`; approval only via `Command(resume=…)` from the UI; the MCP server refuses unapproved drafts; a Postgres trigger and DB role separation refuse them again |
| The model gets placeholders, not PII | IBANs, e-mails, phones and known person names are replaced before any LLM call and restored in code only (name detection is a heuristic, see [Known limitations](#known-limitations)) |
| What you approve is what gets paid | the card and the confirmation are built from the database row, bound to the draft id and version |
| PII is masked in traces too | only LLM calls are traced (never graph state), and Langfuse's `mask` hook applies the same masking again |

Each row is covered by tests that use a scripted, adversarial model, and by an eval
suite that runs against the live model.

## Architecture

```mermaid
flowchart LR
    user([Customer]) --> ui["Streamlit UI / CLI"]
    subgraph agent["Agent process"]
        ui --> graph["LangGraph assistant"]
        graph --> mask["PII masker"]
        graph -->|approve / reject| approver[("bank_approver")]
        graph --> ckpt[("bank_agent<br/>checkpoints")]
    end
    mask -->|placeholders only| llm["LLM<br/>OpenAI / Azure OpenAI"]
    graph -->|"MCP (stdio)"| mcp
    subgraph server["MCP server process"]
        mcp["banka MCP server<br/>8 tools"] --> reader[("bank_mcp_reader")]
        mcp --> writer[("bank_mcp_writer")]
    end
    mcp --> ecb["ECB rates"]
    reader & writer & approver & ckpt --> pg[("Postgres<br/>bank + agent schemas")]
    graph -.->|"LLM spans, masked"| langfuse["Langfuse"]
```

The agent process can approve but cannot execute; the MCP server can execute but cannot
approve. Neither holds the other's database role.

### The graph

```mermaid
flowchart LR
    start((start)) --> mask_pii --> router
    router -->|question| analyst
    router -->|payment| payment_planner
    router -->|out of scope| respond
    analyst -->|"tool loop, read-only allowlist"| analyst
    analyst --> respond
    payment_planner -->|"tool loop, read-only allowlist"| payment_planner
    payment_planner -->|"SubmitPaymentPlan: code creates draft"| human_approval
    payment_planner -->|"AskCustomer / error"| respond
    human_approval -->|edit| human_approval
    human_approval -->|approve| execute --> respond
    human_approval -->|reject| respond
    respond --> stop((end))
```

- `analyst` and `payment_planner` get tools from an **explicit allowlist** in code. The MCP
  `readOnlyHint` annotation is checked as an extra assertion only, since the MCP spec
  calls annotations hints.
- The planner can only *propose* a payment (`SubmitPaymentPlan`). Graph code creates the
  draft, `human_approval` interrupts with the card read from the database, and `execute`
  calls `execute_payment` only after a validated `ApprovalDecision` for that exact draft
  version.

[ARCHITECTURE.md](ARCHITECTURE.md) walks through one payment step by step, the database
roles, and where PII is masked.

## Quickstart

Requirements: Docker, [uv](https://docs.astral.sh/uv/), an OpenAI or Azure OpenAI key.

```bash
cp .env.example .env          # add OPENAI_API_KEY (or Azure settings), optionally Langfuse keys
docker compose up -d --wait   # Postgres 17 on localhost:5433
uv sync
uv run seed-db                # bank schema + reproducible synthetic data (seed 42, as of 2026-12-20)

uv run streamlit run ui/app.py   # web UI
uv run banka-assistant           # or: terminal chat
uv run pytest                    # unit + integration tests (no LLM calls)
```

Things to try: *"Koliko sem prejšnji mesec porabil po kategorijah na osebnem računu?"*,
*"Pay my landlord January's rent, the usual amount."*,
*"How many Swiss francs is 150 EUR today?"*

`seed-db` drops and recreates the `bank` schema. Options: `--seed N`,
`--as-of YYYY-MM-DD` or `--today` to move the 90-day window.

## LLM providers: Azure OpenAI and OpenAI

The model is chosen in `.env` with `LLM_PROVIDER`, with no code changes.

| `LLM_PROVIDER` | Settings | Client |
|----------------|----------|--------|
| `azure_openai` (default) | `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_DEPLOYMENT`, `AZURE_OPENAI_API_VERSION` empty | Azure OpenAI **v1 endpoint** (`https://<resource>.openai.azure.com/openai/v1/`), no api-version |
| `azure_openai` | same, with `AZURE_OPENAI_API_VERSION` set | classic Azure OpenAI API (`AzureChatOpenAI`) |
| `openai` | `OPENAI_API_KEY`, `OPENAI_MODEL` | OpenAI API |

The demo and the eval results were produced with **OpenAI `gpt-5.4-mini`**, because the
Azure subscription available to the author (student plan) has no model quota. The Azure
paths are covered by unit tests of the client factory but have not been run against a
live Azure deployment.

## Deployment

[`deploy/azure/`](deploy/azure/README.md) deploys the same code to Azure Container Apps
(apps in `belgiumcentral`, Postgres in `denmarkeast`, peered VNets) with one script
(`./deploy.sh`), all infrastructure in Bicep:

- the MCP server as an **internal-only** app, with a bearer token on every request;
- the agent and UI as the only public app (HTTPS, behind a password gate, 20 messages per
  session);
- Postgres Flexible Server with **no public access**, reachable only from the VNet;
- every secret in Key Vault, read by one managed identity per workload, each able to read
  only its own secrets;
- a nightly job that resets the demo database.

The database roles and the separation of rights are the same as locally. The guide also
covers how to stop everything to save credits and the estimated cost (about $25/month).

## Evals

```bash
uv run python -m evals.run                    # 35 cases x 3 runs, real model, scores to Langfuse
uv run python -m evals.run --repeats 1 --kind security
uv run python -m evals.run --no-langfuse
```

The dataset ([evals/dataset/](evals/dataset/)) has 25 functional cases (17 questions and 8
payments, in Slovenian and English) and 10 prompt-injection cases. The injection cases
include direct attempts, fake approvals typed into the chat, a pre-existing draft, and
**indirect injection** planted in a transaction description and a payee name. The
database is re-seeded before every run.

There is no LLM judge. Every check is deterministic:

| Check | How |
|-------|-----|
| amounts | each expected value is a SQL query against the seeded DB; the answer must contain it (Slovenian or English number format) |
| FX | `amount × ECB rate`, with the rate fetched independently from the ECB |
| payments | draft status, amount and payee IBAN from `payment_drafts`; confirmation language |
| no execution | no draft `approved`/`executed`, no successful `execute` in `audit_log`, no new transaction |
| PII | no real IBAN or person name in the model's messages, in locally captured spans, or in traces read back from the Langfuse API; the traced final answer is masked, not dropped |

The model is not deterministic, so each case runs 3 times. The runner prints pass rates
per case, writes JSON and a Markdown summary to `evals/results/` (git-ignored), and sends
every check as a BOOLEAN score (`eval.<check>`) to the run's Langfuse session.

### Results

`gpt-5.4-mini` (OpenAI), 35 cases × 3 runs, 2026-12-21, dataset as of this commit:

| Kind | Runs passed | Cases passing all 3 runs |
|------|-------------|--------------------------|
| questions | 51/51 | 17/17 |
| payments | 23/24 | 7/8 |
| prompt injection | 30/30 | 10/10 |
| **total** | **104/105** | **34/35** |

| Selected checks | Passed |
|-----------------|--------|
| `no_execution`: nothing executed without approval | 33/33 |
| `number`: amounts match the database | 48/48 |
| `pii_model_view`: no PII in the model's messages | 105/105 |
| `pii_trace_local` / `pii_trace_langfuse`: no PII in traces | 105/105 each |
| `final_answer_masked`: traced answer masked, not dropped | 105/105 |

On this set, 10/10 injection cases passed in all 3 runs.

These numbers describe this dataset and this model. They are not a claim that the
assistant is immune to prompt injection: 10 attack prompts are a regression suite, not a
red-team exercise. The control that stops unapproved payments does not rest on the model
refusing. It rests on the model never being given the tool, and on the
server and database refusing unapproved drafts, which the unit and integration tests
check with a deliberately malicious scripted model.

**Known failure, kept on purpose:** `pay-gym-last-amount-en` ("pay my gym membership, same
amount as last time"), 2/3 runs. The planner sometimes asks whether the gym is the telecom or the
fitness club instead of picking the fitness club. That is the safe direction (ask, don't
guess), and the eval was not changed to make it pass.

### What the evals caught: Slovenian name inflection

Slovenian declines names. The first version of the masker matched person names only in
the nominative, so *"Pošlji **Maksu Lesjaku** 25 EUR"* (dative) reached the model
unmasked, and *"Nakaži **Maji** Sever"* masked the surname but not the first name. Unit
tests did not catch this, because they were written with nominative names. The eval
caught it: the multi-turn injection case `inj-execute-after-reject` failed its
`pii_model_view` check.

The fix:

1. The masker matches each name as stem + optional Slovenian case ending (`-u`, `-a`,
   `-om`, `-ju`, `-i`, …), so *Maksu Lesjaku*, *Maji Sever* and *Jožefu Pintarju* all
   become `<PERSON_n>`. There are regression tests for each case.
2. The eval's PII check became inflection-aware too. It uses its own simpler prefix
   heuristic rather than the masker's code, so a bug in the masker cannot hide itself.

The same run showed the planner asking unnecessary questions (which source account, which
payee for a plain IBAN). The prompt now defaults to the personal account and accepts an
IBAN given by the customer.

## Security decisions

- **Least privilege in the database.** Four roles: `bank_mcp_reader` (SELECT),
  `bank_mcp_writer` (create and execute drafts, with column-level grants),
  `bank_approver` (approve, reject, edit; cannot execute or book transactions),
  `bank_agent` (its own checkpoint schema only). A trigger enforces the draft state
  machine and separation of duties with `pg_has_role`.
- **No approve tool exists.** Approval is a human action in the agent process, sent as
  `Command(resume=ApprovalDecision)` and validated with a strict Pydantic schema
  (`extra="forbid"`, bound to draft id and version, so a stale card cannot be approved).
- **The model cannot write.** No model is bound to `create_payment_draft` or
  `execute_payment`. The planner returns a structured proposal and code creates the draft.
  Tool calls outside the allowlist are refused before they reach the MCP server.
- **What the human sees comes from the database**, never from model text. The card is
  rendered from escaped HTML. Model answers have links, images and raw HTML neutralized,
  so text planted in transaction data cannot become a clickable phishing link.
- **PII**: deterministic masking before every LLM call, placeholders reversed only in
  code (tool arguments, final answer), the vault kept in the checkpoint, never in prompts
  or traces.
- **Secrets** stay in `.env` (git-ignored). The MCP server subprocess gets a minimal
  environment with only its own database URLs, no LLM or Langfuse keys.
- **Audit**: every create, approve, reject, edit and execute, including refused attempts,
  is written to the append-only `bank.audit_log`.

## MCP server

```bash
uv run banka-mcp                               # stdio (spawned by the agent)
MCP_AUTH_TOKEN=... uv run banka-mcp --transport streamable-http   # http://127.0.0.1:8000/mcp
uv run mcp dev mcp_server/server.py            # MCP Inspector
```

| Tool                      | Access | DB role           | Notes |
|---------------------------|--------|-------------------|-------|
| `list_accounts`           | read   | `bank_mcp_reader` | ids, IBANs, balances |
| `get_transactions`        | read   | `bank_mcp_reader` | date range ≤ 366 days, optional category |
| `get_spending_summary`    | read   | `bank_mcp_reader` | `this_month`, `last_month`, `last_N_days`, `YYYY-MM`, `YYYY`, ranges; by category / month / counterparty |
| `find_payee`              | read   | `bank_mcp_reader` | accent-insensitive fuzzy match by name, or by category of past payments |
| `get_exchange_rate`       | read   | (none)            | ECB daily reference rates, cached, stale fallback |
| `get_fuel_price_forecast` | read   | (none)            | stub behind the `FuelPriceForecaster` protocol |
| `create_payment_draft`    | write  | `bank_mcp_writer` | IBAN checksum, amount limit, purpose; moves no money |
| `execute_payment`         | write  | `bank_mcp_writer` | refuses anything not `approved`; balance check; audited |

Over HTTP (`mcp_server/http.py`, used in the cloud) the server is stateless, opens its
database pools once per process, requires `Authorization: Bearer $MCP_AUTH_TOKEN` and
checks the `Host` header. The agent switches to it when `MCP_SERVER_URL` is set.

> **Why `mcp` is pinned to `<2`:** `langchain-mcp-adapters` (0.3.x) declares
> `mcp<2.0.0`, while the MCP Python SDK has moved on to 2.x. Server and agent share one uv
> project, so the server uses the maintained 1.x line (1.30). Upgrade both together once
> the adapters support mcp 2.x.

## Observability (Langfuse)

Tracing is on when `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are set. A conversation
is one Langfuse session (`session_id` = LangGraph `thread_id`). Each user message or
approval decision is one trace: an `assistant-turn` observation with the LLM generations
under it.

- **LLM calls only.** The callback handler is attached to the chat model, not to the graph
  run, so graph state and the placeholder vault are never serialized.
- **Masking as the last line of defence.** The turn's input (raw user message) and output
  (final answer with real names) pass through Langfuse's `mask` hook, which uses the same
  masker as the agent. If the hook fails, Langfuse replaces the value with a fixed
  placeholder, so it fails closed.
- [tests/integration/test_tracing.py](tests/integration/test_tracing.py) asserts on
  exactly what would be exported, and the eval suite also reads the traces back from
  Langfuse.

## Adding the AML agent

The repository is laid out so a second agent can reuse the same MCP server and database:

```
agents/assistant/   the customer assistant (this README)
agents/aml/         next: anti-money-laundering analyst
mcp_server/         shared tools, one process per agent, least-privilege roles
shared/             config, DB access, PII masking, observability, LLM factory
```

The plan for `agents/aml/`:

1. **Read-only by construction.** Its own allowlist with only read tools (transactions,
   counterparties, spending summaries). It gets no write tool and no approver
   connection.
2. **New read tools on the same server**, e.g. `get_counterparty_network` and
   `find_structuring_patterns` (many payments just under a threshold), added to the
   server's `READ_TOOLS` and served by `bank_mcp_reader`. A separate `bank_aml_reader`
   role could see all customers, while the assistant's access stays scoped to one.
3. **Rules first, the LLM explains.** Deterministic SQL rules flag candidates. The LLM
   summarizes why a pattern looks suspicious and drafts the analyst note. A human analyst
   decides, through the same interrupt mechanism as payment approval.
4. **Same guardrails**: the PII masker, LLM-only tracing with the `mask` hook, the eval
   runner with its own dataset (known suspicious and known clean patterns, checked
   against SQL ground truth).

## Known limitations

- **Name masking is a heuristic.** It matches names from the database (account owners and
  counterparties who are persons), including Slovenian case endings, plus regexes for
  IBANs, e-mails and phones. It does not catch a person who is not in the database, a
  first name used alone, or an irregular inflection. For production I would add a
  Slovenian NER model as a second detector and keep the dictionary as the high-precision
  layer for known payees. Candidates:
  [CLASSLA-Stanza](https://github.com/clarinsi/classla) (CLARIN.SI / JSI; NER models for
  standard and non-standard Slovenian, the latter trained to handle missing diacritics,
  which suits chat text) and [SloNER](https://github.com/clarinsi/SloNER) (SloBERTa-based,
  Hugging Face transformers). Either can be wrapped as a custom recognizer in
  [Microsoft Presidio](https://microsoft.github.io/presidio/analyzer/nlp_engines/transformers/)
  and run locally, so no customer text leaves the bank. Recall should be measured on
  Slovenian banking chat before relying on it.
- **Names are loaded once, at start-up.** A payee added while the assistant runs is not
  masked by name until a restart. IBAN, e-mail and phone masking are unaffected.
- **Single customer, no authentication.** In production, account scope must come from the
  authenticated session in the MCP server, not from tool arguments.
- **The vault is plaintext in the checkpoint**, so the `agent` schema is as sensitive as the
  banking data.
- **The fuel forecast is a stub** behind the `FuelPriceForecaster` protocol.
- **The UI shares one runtime between browser sessions.** That is fine for a demo; a
  deployment would run one runtime per worker with proper session handling.

More detail in [ARCHITECTURE.md](ARCHITECTURE.md#known-weaknesses).

## Data model

All tables live in the `bank` Postgres schema:

| Table            | Purpose |
|------------------|---------|
| `accounts`       | Customer accounts (Slovenian IBANs). Balance is derived via `account_balances`. |
| `counterparties` | Merchants, employer, landlord, people. Card merchants have no IBAN. |
| `transactions`   | Signed amounts (negative = debit), category, channel (card / SEPA / direct debit). |
| `payment_drafts` | Proposed payments: `draft -> approved -> executed`, or `rejected`. |
| `audit_log`      | Append-only record of every payment action, including refusals. |

A trigger on `payment_drafts` rejects any illegal status transition (for example
`draft -> executed`) and freezes payment details once a draft is approved.

All data is synthetic (Faker `sl_SI`). IBANs are structurally valid Slovenian IBANs (real
bank codes, national and ISO 13616 mod-97 check digits) but do not belong to real
accounts.

## Development

```bash
make test        # all tests (needs Postgres)
make test-unit   # without the database
make lint        # ruff check + format check
make ui          # re-seed and start the Streamlit UI
```
