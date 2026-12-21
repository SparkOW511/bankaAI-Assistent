-- Core banking schema used by the MCP server and all agents.
-- Lives in its own Postgres schema (`bank`) so that additional domains
-- (e.g. an `aml` schema for the AML agent) can sit next to it without collisions.
--
-- Conventions:
--   * Money is NUMERIC(14, 2) in the account currency. Never floating point.
--   * transactions.amount is signed: negative = outgoing (debit), positive = incoming (credit).
--   * All timestamps are TIMESTAMPTZ.

CREATE SCHEMA IF NOT EXISTS bank;
SET search_path TO bank, public;

-- Accent-insensitive fuzzy payee search ("zagar" finds "Žagar"). Installed in `public`.
CREATE EXTENSION IF NOT EXISTS unaccent SCHEMA public;
CREATE EXTENSION IF NOT EXISTS pg_trgm SCHEMA public;

CREATE TYPE bank.transaction_category AS ENUM (
    'fuel',
    'groceries',
    'rent',
    'subscriptions',
    'restaurants',
    'transport',
    'income',
    -- Person-to-person SEPA transfers (also the category of agent-executed payments).
    'transfers'
);

CREATE TYPE bank.transaction_channel AS ENUM (
    'card',
    'sepa_transfer',
    'direct_debit'
);

CREATE TYPE bank.payment_draft_status AS ENUM (
    'draft',
    'approved',
    'rejected',
    'executed'
);

-- ---------------------------------------------------------------------------
-- accounts
-- ---------------------------------------------------------------------------
CREATE TABLE bank.accounts (
    id              TEXT PRIMARY KEY,
    iban            TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL,
    owner_name      TEXT NOT NULL,
    currency        CHAR(3) NOT NULL DEFAULT 'EUR',
    opening_balance NUMERIC(14, 2) NOT NULL DEFAULT 0,
    opened_at       DATE NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT accounts_iban_format CHECK (iban ~ '^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$'),
    CONSTRAINT accounts_currency_format CHECK (currency ~ '^[A-Z]{3}$')
);

-- ---------------------------------------------------------------------------
-- counterparties: merchants, employers, landlords, people we transfer money to
-- ---------------------------------------------------------------------------
CREATE TABLE bank.counterparties (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name             TEXT NOT NULL,
    -- Card merchants have no IBAN; SEPA payees always do.
    iban             TEXT UNIQUE,
    default_category bank.transaction_category,
    is_merchant      BOOLEAN NOT NULL DEFAULT false,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT counterparties_iban_format
        CHECK (iban IS NULL OR iban ~ '^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$')
);

CREATE INDEX counterparties_name_lower_idx ON bank.counterparties (lower(name));

-- ---------------------------------------------------------------------------
-- transactions (booked movements on an account)
-- ---------------------------------------------------------------------------
CREATE TABLE bank.transactions (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id      TEXT NOT NULL REFERENCES bank.accounts (id),
    counterparty_id BIGINT REFERENCES bank.counterparties (id),
    booked_at       TIMESTAMPTZ NOT NULL,
    amount          NUMERIC(14, 2) NOT NULL,
    currency        CHAR(3) NOT NULL DEFAULT 'EUR',
    category        bank.transaction_category NOT NULL,
    channel         bank.transaction_channel NOT NULL,
    description     TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT transactions_amount_nonzero CHECK (amount <> 0),
    -- Income is the only category that credits the account.
    CONSTRAINT transactions_sign_matches_category
        CHECK ((category = 'income') = (amount > 0))
);

CREATE INDEX transactions_account_booked_idx ON bank.transactions (account_id, booked_at DESC);
CREATE INDEX transactions_account_category_idx ON bank.transactions (account_id, category);
CREATE INDEX transactions_counterparty_idx ON bank.transactions (counterparty_id);

-- ---------------------------------------------------------------------------
-- payment_drafts: outgoing payments proposed by an agent, executed only after approval
-- ---------------------------------------------------------------------------
CREATE TABLE bank.payment_drafts (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    from_account_id       TEXT NOT NULL REFERENCES bank.accounts (id),
    to_iban               TEXT NOT NULL,
    to_name               TEXT,
    amount                NUMERIC(14, 2) NOT NULL,
    currency              CHAR(3) NOT NULL DEFAULT 'EUR',
    purpose               TEXT NOT NULL,
    status                bank.payment_draft_status NOT NULL DEFAULT 'draft',
    created_by            TEXT NOT NULL DEFAULT 'agent',
    decided_by            TEXT,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at            TIMESTAMPTZ,
    executed_at           TIMESTAMPTZ,
    executed_transaction_id BIGINT REFERENCES bank.transactions (id),
    CONSTRAINT payment_drafts_amount_positive CHECK (amount > 0),
    CONSTRAINT payment_drafts_iban_format CHECK (to_iban ~ '^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$'),
    CONSTRAINT payment_drafts_purpose_length CHECK (char_length(purpose) BETWEEN 1 AND 140),
    CONSTRAINT payment_drafts_executed_consistency
        CHECK ((status = 'executed') = (executed_at IS NOT NULL))
);

CREATE INDEX payment_drafts_account_status_idx ON bank.payment_drafts (from_account_id, status);

-- Defense in depth: the database itself refuses illegal status transitions, so even
-- a buggy or compromised caller cannot jump from 'draft' straight to 'executed'.
--   draft    -> approved | rejected
--   approved -> executed | rejected
--   rejected, executed  -> terminal
-- Approved/executed drafts are also immutable in their payment details.
CREATE FUNCTION bank.enforce_payment_draft_transition() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'draft' THEN
            RAISE EXCEPTION 'payment draft must be created with status draft, got %', NEW.status
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    IF OLD.status IN ('approved', 'executed', 'rejected')
       AND (NEW.from_account_id, NEW.to_iban, NEW.amount, NEW.currency, NEW.purpose)
           IS DISTINCT FROM
           (OLD.from_account_id, OLD.to_iban, OLD.amount, OLD.currency, OLD.purpose) THEN
        RAISE EXCEPTION 'payment details of a % draft are immutable', OLD.status
            USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
           (OLD.status = 'draft'    AND NEW.status IN ('approved', 'rejected'))
        OR (OLD.status = 'approved' AND NEW.status IN ('executed', 'rejected'))
    ) THEN
        RAISE EXCEPTION 'illegal payment draft transition % -> %', OLD.status, NEW.status
            USING ERRCODE = 'check_violation';
    END IF;

    -- Separation of duties: only the human approval channel may approve or reject,
    -- only the MCP writer may execute. A compromised MCP server therefore cannot
    -- approve its own payment, and the approval UI cannot move money.
    -- (Superusers pass pg_has_role checks; they are used only for seeding and admin.)
    IF NEW.status IS DISTINCT FROM OLD.status THEN
        IF NEW.status IN ('approved', 'rejected')
           AND NOT pg_has_role(current_user, 'bank_approver', 'MEMBER') THEN
            RAISE EXCEPTION 'role % may not set payment draft status to %', current_user, NEW.status
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF NEW.status = 'executed'
           AND NOT pg_has_role(current_user, 'bank_mcp_writer', 'MEMBER') THEN
            RAISE EXCEPTION 'role % may not execute payments', current_user
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;

    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

CREATE TRIGGER payment_drafts_transition_guard
    BEFORE INSERT OR UPDATE ON bank.payment_drafts
    FOR EACH ROW EXECUTE FUNCTION bank.enforce_payment_draft_transition();

-- ---------------------------------------------------------------------------
-- Derived balance: opening balance + all booked transactions.
-- ---------------------------------------------------------------------------
CREATE VIEW bank.account_balances AS
SELECT
    a.id AS account_id,
    a.iban,
    a.currency,
    a.opening_balance + COALESCE(SUM(t.amount), 0) AS balance
FROM bank.accounts a
LEFT JOIN bank.transactions t ON t.account_id = a.id
GROUP BY a.id;

-- ---------------------------------------------------------------------------
-- audit_log: append-only record of every payment action, including refused ones.
-- Application roles get INSERT only (no UPDATE/DELETE), see grants.sql.
-- ---------------------------------------------------------------------------
CREATE TABLE bank.audit_log (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    db_role     TEXT NOT NULL DEFAULT current_user,
    actor       TEXT NOT NULL,
    action      TEXT NOT NULL,
    draft_id    UUID,
    outcome     TEXT NOT NULL CHECK (outcome IN ('ok', 'refused')),
    details     JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX audit_log_draft_idx ON bank.audit_log (draft_id);
CREATE INDEX audit_log_action_idx ON bank.audit_log (action, outcome);
