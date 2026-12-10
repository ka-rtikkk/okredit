"""Integration and unit tests for Phase 3 Neon PostgreSQL double-entry ledger engine."""

from __future__ import annotations

import uuid
from datetime import date

import pytest

from app.db.init_db import get_connection, init_db
from app.ledger import (
    audit_ledger,
    calculate_daily_installment_paise,
    collect_daily_installment,
    disburse_loan,
)


@pytest.fixture(scope="module", autouse=True)
def ensure_schema_initialized() -> None:
    tables = init_db()
    assert set(tables) == {"accounts", "ledger_entries", "loans", "repayment_schedule"}


def test_reducing_balance_amortization_exact_paisa_remainder() -> None:
    # Zero-interest odd split: 10,000 paise over 3 days -> 3333 + 3333 + 3334 == 10,000
    daily_zero, sched_zero = calculate_daily_installment_paise(
        principal_paise=10_000, apr_bps=0, tenure_days=3, start_date=date(2026, 12, 10)
    )
    assert daily_zero == 3333
    assert [r.principal_due_paise for r in sched_zero] == [3333, 3333, 3334]
    assert sum(r.principal_due_paise for r in sched_zero) == 10_000
    assert all(r.interest_due_paise == 0 for r in sched_zero)

    # Reducing-balance interest with prime principal & prime tenure
    principal = 350_017  # INR 3,500.17
    daily_emi, sched = calculate_daily_installment_paise(
        principal_paise=principal, apr_bps=2400, tenure_days=17, start_date=date(2026, 12, 10)
    )
    assert daily_emi > principal // 17
    assert len(sched) == 17
    assert sum(r.principal_due_paise for r in sched) == principal
    # Reducing balance: day 1 interest strictly exceeds final day interest
    assert sched[0].interest_due_paise > sched[-1].interest_due_paise > 0


def test_disburse_and_full_repayment_lifecycle_closes_loan() -> None:
    borrower_id = f"test-rider-{uuid.uuid4().hex[:10]}"
    disb_key = f"idem-disb-{uuid.uuid4().hex}"

    receipt = disburse_loan(
        borrower_id=borrower_id,
        principal_paise=5000_00,
        apr_bps=2400,
        tenure_days=5,
        pd_score=0.0197,
        shap_reasons=[{"feature": "NumberOfTimes90DaysLate", "shap_value": -0.195}],
        idempotency_key=disb_key,
    )
    assert receipt.status == "ACTIVE"
    assert receipt.schedule_count == 5
    assert receipt.duplicate is False

    # Idempotent disbursement check
    dup_disb = disburse_loan(
        borrower_id=borrower_id,
        principal_paise=5000_00,
        apr_bps=2400,
        tenure_days=5,
        pd_score=0.0197,
        idempotency_key=disb_key,
    )
    assert dup_disb.duplicate is True
    assert dup_disb.loan_id == receipt.loan_id

    # Pay days 1..5 in full and verify ACTIVE -> CLOSED transition
    for day_num in range(1, 6):
        col = collect_daily_installment(
            loan_id=receipt.loan_id,
            day_number=day_num,
            simulated_balance_paise=2000_00,
            idempotency_key=f"idem-pay-{receipt.loan_id}-d{day_num}",
        )
        assert col.outcome == "PAID"
        assert col.installment_status == "PAID"
        expected_loan_status = "CLOSED" if day_num == 5 else "ACTIVE"
        assert col.loan_status == expected_loan_status

    # Borrower receivable account net balance must settle to exact 0 paise upon loan closure
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN le.entry_type = 'DEBIT' THEN le.amount_paise ELSE 0 END), 0)
                    - COALESCE(SUM(CASE WHEN le.entry_type = 'CREDIT' THEN le.amount_paise ELSE 0 END), 0)
                    AS net_receivable_paise
                FROM ledger_entries le
                JOIN accounts a ON a.id = le.account_id
                WHERE a.owner_type = 'BORROWER' AND a.owner_id = %s;
                """,
                (borrower_id,),
            )
            row = cur.fetchone()
            assert row is not None
            assert int(row["net_receivable_paise"]) == 0

    audit = audit_ledger()
    assert audit.is_balanced is True
    assert audit.imbalanced_groups == []


def test_collection_idempotency_returns_existing_receipt() -> None:
    borrower_id = f"test-idem-{uuid.uuid4().hex[:10]}"
    receipt = disburse_loan(
        borrower_id=borrower_id,
        principal_paise=3000_00,
        apr_bps=1800,
        tenure_days=6,
        pd_score=0.0850,
    )

    idem_key = f"idem-collect-{uuid.uuid4().hex}"
    first = collect_daily_installment(
        loan_id=receipt.loan_id,
        day_number=1,
        simulated_balance_paise=1500_00,
        idempotency_key=idem_key,
    )
    assert first.outcome == "PAID"
    assert first.duplicate is False
    assert first.transaction_group_id is not None

    audit_before = audit_ledger()

    # Exact duplicate idempotency_key must return existing receipt without double-charging
    second = collect_daily_installment(
        loan_id=receipt.loan_id,
        day_number=1,
        simulated_balance_paise=1500_00,
        idempotency_key=idem_key,
    )
    assert second.duplicate is True
    assert second.outcome == "DUPLICATE"
    assert second.transaction_group_id == first.transaction_group_id
    assert second.debited_paise == first.debited_paise

    audit_after = audit_ledger()
    assert audit_after.entry_count == audit_before.entry_count
    assert audit_after.total_debit_paise == audit_before.total_debit_paise
    assert audit_after.is_balanced is True


def test_insufficient_balance_grace_to_overdue_and_cure() -> None:
    borrower_id = f"test-grace-{uuid.uuid4().hex[:10]}"
    receipt = disburse_loan(
        borrower_id=borrower_id,
        principal_paise=4000_00,
        apr_bps=2400,
        tenure_days=8,
        pd_score=0.1415,
    )

    # Attempts 1, 2, 3 on low balance (INR 10.00 < ~INR 504 daily due) stay in GRACE (up to 3 days)
    for attempt in (1, 2, 3):
        miss = collect_daily_installment(
            loan_id=receipt.loan_id,
            day_number=1,
            simulated_balance_paise=10_00,
            idempotency_key=f"idem-miss-{receipt.loan_id}-{attempt}",
        )
        assert miss.outcome == "INSUFFICIENT_FUNDS"
        assert miss.installment_status == "FAILED_RETRY"
        assert miss.retry_count == attempt
        assert miss.loan_status == "GRACE"
        assert miss.debited_paise == 0

    # Attempt 4 (> 3 grace days) transitions loan to OVERDUE
    overdue = collect_daily_installment(
        loan_id=receipt.loan_id,
        day_number=1,
        simulated_balance_paise=10_00,
        idempotency_key=f"idem-miss-{receipt.loan_id}-4",
    )
    assert overdue.outcome == "INSUFFICIENT_FUNDS"
    assert overdue.installment_status == "FAILED_RETRY"
    assert overdue.retry_count == 4
    assert overdue.loan_status == "OVERDUE"

    # Subsequent successful collection cures the failed installment and restores loan to ACTIVE
    cured = collect_daily_installment(
        loan_id=receipt.loan_id,
        day_number=1,
        simulated_balance_paise=2500_00,
        idempotency_key=f"idem-cure-{receipt.loan_id}-1",
    )
    assert cured.outcome == "PAID"
    assert cured.installment_status == "PAID"
    assert cured.loan_status == "ACTIVE"

    audit = audit_ledger()
    assert audit.is_balanced is True
