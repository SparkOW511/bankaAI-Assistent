-- Least-privilege grants for application roles. Applied after schema.sql.
-- Roles are created (cluster-wide) by shared.db.roles.ensure_roles().
--
--   bank_mcp_reader  read-only MCP tools          SELECT on business tables
--   bank_mcp_writer  create + execute payments     no approval, no editing of drafts
--   bank_approver    human approval channel        approve / reject / edit drafts, no booking

GRANT USAGE ON SCHEMA bank TO bank_mcp_reader, bank_mcp_writer, bank_approver;

-- Reader: business data only, not the audit log.
GRANT SELECT ON bank.accounts, bank.counterparties, bank.transactions, bank.payment_drafts,
                bank.account_balances
    TO bank_mcp_reader;

-- Writer
GRANT SELECT ON bank.accounts, bank.counterparties, bank.transactions, bank.payment_drafts,
                bank.account_balances
    TO bank_mcp_writer;
GRANT INSERT ON bank.payment_drafts, bank.transactions, bank.counterparties, bank.audit_log
    TO bank_mcp_writer;
-- Column-level: the writer can only flip a draft to executed, never touch payment details.
GRANT UPDATE (status, executed_at, executed_transaction_id) ON bank.payment_drafts
    TO bank_mcp_writer;

-- Approver
GRANT SELECT ON bank.accounts, bank.counterparties, bank.payment_drafts TO bank_approver;
GRANT INSERT ON bank.audit_log TO bank_approver;
GRANT UPDATE (status, decided_by, decided_at, to_iban, to_name, amount, purpose)
    ON bank.payment_drafts TO bank_approver;
