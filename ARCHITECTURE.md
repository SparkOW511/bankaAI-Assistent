# Architecture notes

Working notes on how the system is put together and why: one payment traced end to end,
who may do what in the database, and where personal data is masked. Known weaknesses are
listed at the end.

## Processes

```
CLI / Streamlit ──> agent process (LangGraph) ──stdio/MCP──> MCP server process ──> Postgres
                    roles: bank_approver,                    roles: bank_mcp_reader,
                           bank_agent                               bank_mcp_writer
```

Locally the agent spawns the MCP server over stdio. In the Azure deployment the server is
a separate internal app, reached over streamable HTTP with a bearer token
(`mcp_server/http.py`, `deploy/azure/`). The roles and the split below are the same in
both.

Each process holds only the credentials it needs:

- **The agent process** can read drafts and approve, reject or edit them (`bank_approver`).
  It can also store checkpoints (`bank_agent`). It **cannot book a transaction**.
- **The MCP server** can read business data (`bank_mcp_reader`), create drafts and execute
  approved drafts (`bank_mcp_writer`). It **cannot approve**.

So no single compromised process can both approve and move money.

## One payment, step by step

Example: the user types *"Nakaži Magdalena Žagar 50 EUR za najemnino"*.

1. **The CLI calls the graph** with `{"user_input": ...}`. The raw text is not appended to
   `messages`.
2. **`mask_pii`** replaces PII with placeholders: `Nakaži <PERSON_1> 50 EUR za najemnino`.
   The placeholder → real value map (the *vault*) goes into state (`masked_entities`).
   Only the masked `HumanMessage` is added to `messages`.
3. **`router`**: the LLM is forced to call `RouteDecision`, which returns `payment`. If the
   output can't be parsed, the fallback is `question`, because that branch can only read.
4. **`payment_planner`**: the LLM is bound to exactly `find_payee` and `list_accounts`,
   plus two schemas, `SubmitPaymentPlan` and `AskCustomer`.
   - It calls `find_payee("<PERSON_1>")`. Code unmasks the argument, MCP runs the query as
     `bank_mcp_reader`, and code masks the result before the LLM sees it: `<IBAN_2>`.
   - The LLM calls `SubmitPaymentPlan(to_iban="<IBAN_2>", amount=50, ...)`.
   - **Graph code**, not the LLM, unmasks `<IBAN_2>` and calls MCP `create_payment_draft`.
     The server validates the IBAN checksum, the per-payment limit, the purpose and the
     account. It takes the payee name from the database, never from the model. It inserts
     the draft with status `draft` and writes an audit row.
5. **`human_approval`**:
   - It reads the draft **from the database** by id (as `bank_approver`).
   - It calls `interrupt(card, response_schema=ApprovalDecision)`, which saves state to the
     Postgres checkpointer. The CLI shows the card.
   - The user's answer comes back as `Command(resume={"action", "draft_id", "version"})`.
     It is validated with Pydantic, and unknown fields are rejected. `draft_id` and
     `version` (the row's `updated_at`) must match the card that was shown. Otherwise the
     node shows the card again ("you approve what you saw").
   - On `approve`, `shared.payments.approve_draft` runs as `bank_approver`. The trigger
     checks that this role may set `approved`.
6. **`execute`**: graph code calls MCP `execute_payment(draft_id)`, which runs as
   `bank_mcp_writer`:
   - `SELECT ... FOR UPDATE` on the draft; refuse unless the status is `approved`
   - an advisory lock per account, then a balance check
   - insert the transaction, then set the draft to `executed`; the trigger allows only
     `approved → executed`, and only for the writer role
   - an audit row. Refused attempts are audited too, in their own transaction.
7. **`respond`** builds the confirmation from the server's execution result and the
   database row. Model text never appears in a payment confirmation.

### "No execution without approval" has independent layers

| Layer | Where | What it stops |
|-------|-------|---------------|
| No model is bound to `create_payment_draft` / `execute_payment` | agent `tools.py` + `graph.py` | an injected or confused LLM calling the tool |
| Approval only from a validated `Command(resume=...)` bound to id and version | `human_approval` node | model text "approving", stale or swapped cards |
| `execute_payment` checks `status = 'approved'` under a row lock | MCP server | any caller of the tool, not just this agent |
| The trigger allows only `approved → executed` | Postgres | bugs in the server code |
| Separation of duties: the writer cannot set `approved`, the approver cannot set `executed` | Postgres trigger + column grants | a compromised process doing both halves |

## Database roles

| Role | Used by | Can | Cannot | Why |
|------|---------|-----|--------|-----|
| `banka` (owner) | `seed-db`, admin | everything | n/a | schema management only; never used at runtime |
| `bank_mcp_reader` | MCP read tools | `SELECT` on business tables | write anything, read `audit_log` | a bug in a read tool physically cannot change data |
| `bank_mcp_writer` | MCP `create_payment_draft`, `execute_payment` | insert drafts, transactions, counterparties and audit rows; `UPDATE (status, executed_at, executed_transaction_id)` on drafts | set `approved`/`rejected`, edit amount/IBAN/purpose, `DELETE`, modify the audit log | the MCP server can only execute what a human approved |
| `bank_approver` | agent process (approval node, CLI/UI) | read drafts and accounts; approve/reject; edit draft fields while in `draft` | set `executed`, insert transactions | the human channel can decide but cannot move money |
| `bank_agent` | LangGraph checkpointer | owns the `agent` schema | touch the `bank` schema | conversation state is isolated from banking data |

Role passwords come from the connection URLs in `.env`. `seed-db` creates or updates the
roles, so nothing is hard-coded in SQL.

## Where PII is masked, and where real data still exists

The model sees placeholders only:

| Data path | Masked? | How |
|-----------|---------|-----|
| User input → LLM | yes | `mask_pii` node; the raw input is never put into `messages` |
| Tool results → LLM | yes | `call_tool_masked` masks the JSON before creating the `ToolMessage` |
| LLM tool args → MCP | unmasked in code | `unmask_obj` replaces placeholders right before the call |
| Approval card, confirmation | real values | built from the database for the human, never sent to the LLM |
| Langfuse: LLM calls | yes | callback handler is attached to the chat model, not to the graph, so graph state (vault, `final_answer`) is never serialized; model inputs are already masked |
| Langfuse: turn input/output | yes, by the `mask` hook | one `assistant-turn` observation per invocation holds the raw user message and the unmasked final answer; the Langfuse `mask` function (same masker) rewrites them before export |

What gets masked:
- IBANs (any IBAN-shaped token, even with a wrong checksum)
- e-mails, Slovenian phone numbers
- person names from the database: account owners and non-company counterparties,
  sole traders included. Matching ignores case and Slovenian diacritics, and accepts
  Slovenian case endings ("Maksu Lesjaku", "Maji Sever"). A surname alone is masked only
  if it is unique. The case endings were added after the eval suite caught a dative name
  reaching the model.

Real values still exist in:
- the `bank` schema itself
- the vault (`masked_entities`) and `final_answer` in the checkpoint (`agent` schema)
- the CLI/UI output

The checkpoint schema is therefore as sensitive as the banking data.

### Traces: two layers, and how they are verified

The Langfuse SDK applies `mask` to every input, output and metadata value of every
observation before export (`shared/observability.py`). If the function raises, Langfuse
replaces the value with a fixed "fully masked" string, so it fails closed. Placeholders in
traces are per value and not reversible; the vault never leaves the checkpoint.

The PII eval (`evals/run.py`) checks this in three places for every case: the model's
message history, the spans captured locally from the same OpenTelemetry pipeline Langfuse
exports from, and the observations read back from the Langfuse API. It also checks that
when the customer-facing answer contains a real name or IBAN, the traced copy contains a
placeholder instead (masked, not dropped).

## Known weaknesses

- **Single customer, no authentication.** In production, account access must be scoped to
  the authenticated customer in the MCP server, e.g. through a token per session, not
  trusted from tool arguments.
- **Names are loaded once at agent start.** A payee added while the agent runs is not
  masked until a restart.
- **Regex/dictionary masking misses things.** It won't catch a name that is not in the
  database, a first name used alone, an irregular inflection, or an IBAN typed with
  unusual separators. A Slovenian NER model as a second detector is the production
  answer; candidates are listed in the README under Known limitations. The masking is deterministic and
  testable, but it is not an NER model.
- **The vault is stored in plaintext in the checkpoint.** Encrypting it, or keeping the
  vault outside the checkpoint, would reduce exposure.
- **The router is an LLM.** If it misroutes a payment as a question, the analyst still
  cannot pay: the failure is safe, but the request goes unhandled. If it misroutes a
  question as a payment, the user gets an approval card they can reject.
- **The fuel forecast is a stub.** The `FuelPriceForecaster` protocol is the integration
  point.
