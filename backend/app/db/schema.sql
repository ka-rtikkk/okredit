-- Okredit Phase 3: Double-Entry Micro-Repayment Ledger Schema (Lakebase Postgres on Neon)
-- All monetary quantities are stored strictly in integer paise (BIGINT, 1 INR = 100 paise).

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS accounts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_type TEXT NOT NULL CHECK (owner_type IN ('LENDER_POOL', 'BORROWER', 'INTEREST_INCOME')),
    owner_id TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_accounts_owner UNIQUE (owner_type, owner_id)
);

CREATE TABLE IF NOT EXISTS loans (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    borrower_id TEXT NOT NULL,
    principal_paise BIGINT NOT NULL CHECK (principal_paise > 0),
    apr_bps INT NOT NULL CHECK (apr_bps >= 0),
    tenure_days INT NOT NULL CHECK (tenure_days > 0),
    daily_debit_paise BIGINT NOT NULL CHECK (daily_debit_paise > 0),
    pd_score NUMERIC(5, 4) NOT NULL CHECK (pd_score >= 0 AND pd_score <= 1),
    shap_reasons JSONB NOT NULL DEFAULT '[]'::jsonb,
    status TEXT NOT NULL CHECK (
        status IN ('OFFERED', 'ACTIVE', 'GRACE', 'OVERDUE', 'CLOSED', 'DEFAULTED')
    ),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_loans_borrower_status ON loans (borrower_id, status);

CREATE TABLE IF NOT EXISTS repayment_schedule (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    loan_id UUID NOT NULL REFERENCES loans(id) ON DELETE CASCADE,
    day_number INT NOT NULL CHECK (day_number >= 1),
    due_date DATE NOT NULL,
    principal_due_paise BIGINT NOT NULL CHECK (principal_due_paise >= 0),
    interest_due_paise BIGINT NOT NULL CHECK (interest_due_paise >= 0),
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (
        status IN ('PENDING', 'PAID', 'FAILED_RETRY', 'WAIVED')
    ),
    retry_count INT NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
    CONSTRAINT uq_repayment_loan_day UNIQUE (loan_id, day_number)
);

CREATE INDEX IF NOT EXISTS idx_repayment_schedule_loan_status
    ON repayment_schedule (loan_id, status, day_number);

CREATE TABLE IF NOT EXISTS ledger_entries (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    transaction_group_id UUID NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    account_id UUID NOT NULL REFERENCES accounts(id),
    entry_type TEXT NOT NULL CHECK (entry_type IN ('DEBIT', 'CREDIT')),
    amount_paise BIGINT NOT NULL CHECK (amount_paise > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_ledger_entries_group ON ledger_entries (transaction_group_id);
CREATE INDEX IF NOT EXISTS idx_ledger_entries_account ON ledger_entries (account_id);
