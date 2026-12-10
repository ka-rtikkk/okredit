"""Double-entry micro-repayment ledger and daily collection engine for Okredit.

Invariants enforced across every operation:
1. All currency amounts are stored and computed in integer paise (1 INR = 100 paise).
2. Reducing-balance daily amortization adjusts the final day's principal so that
   SUM(principal_due_paise) == principal_paise to the exact single paisa.
3. Every monetary movement writes balanced DEBIT and CREDIT rows sharing a single
   `transaction_group_id` inside one ACID PostgreSQL transaction.
4. `collect_daily_installment` acquires `SELECT ... FOR UPDATE` row locks, enforces
   idempotency via `idempotency_key`, and drives `ACTIVE -> GRACE (1..3 days) -> OVERDUE`
   or `CLOSED` state transitions.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Literal, NamedTuple

from pydantic import BaseModel, Field

from app.db.init_db import DictConnection, DictCursor, get_connection

GRACE_MAX_DAYS: int = 3


class ScheduleInstallment(BaseModel):
    """Single day's scheduled principal and interest breakdown in integer paise."""

    day_number: int = Field(..., ge=1)
    due_date: date
    principal_due_paise: int = Field(..., ge=0)
    interest_due_paise: int = Field(..., ge=0)

    @property
    def total_due_paise(self) -> int:
        return self.principal_due_paise + self.interest_due_paise


class AmortizationPlan(NamedTuple):
    """Return tuple from `calculate_daily_installment_paise`: (daily_debit_paise, schedule)."""

    daily_debit_paise: int
    schedule: list[ScheduleInstallment]


class DisbursementReceipt(BaseModel):
    """Result returned by `disburse_loan`."""

    loan_id: str
    borrower_id: str
    status: str
    principal_paise: int
    daily_debit_paise: int
    tenure_days: int
    transaction_group_id: str
    schedule_count: int
    duplicate: bool = False


class CollectionReceipt(BaseModel):
    """Result returned by `collect_daily_installment`."""

    loan_id: str
    day_number: int
    idempotency_key: str
    outcome: Literal["PAID", "INSUFFICIENT_FUNDS", "DUPLICATE", "ALREADY_PAID"]
    loan_status: str
    installment_status: str
    retry_count: int
    debited_paise: int
    principal_paid_paise: int
    interest_paid_paise: int
    transaction_group_id: str | None = None
    duplicate: bool = False


class LedgerAuditResult(BaseModel):
    """Double-entry balance verification report returned by `audit_ledger`."""

    is_balanced: bool
    total_debit_paise: int
    total_credit_paise: int
    transaction_group_count: int
    entry_count: int
    imbalanced_groups: list[dict[str, Any]] = Field(default_factory=list)


def calculate_daily_installment_paise(
    principal_paise: int,
    apr_bps: int,
    tenure_days: int,
    *,
    start_date: date | None = None,
) -> AmortizationPlan:
    """Compute reducing-balance daily EMI in paise + full schedule with exact final-day adjustment.

    - `apr_bps`: Annual Percentage Rate in basis points (e.g., 2400 = 24.00% APR).
    - Daily periodic rate `r = (apr_bps / 10_000) / 365`.
    - Returns `AmortizationPlan(daily_debit_paise, schedule)` so callers can either unpack
      `daily_debit_paise, schedule = calculate_daily_installment_paise(...)` or access attributes.
    """
    if principal_paise <= 0:
        raise ValueError("principal_paise must be > 0")
    if apr_bps < 0:
        raise ValueError("apr_bps must be >= 0")
    if tenure_days <= 0:
        raise ValueError("tenure_days must be > 0")

    anchor_date = start_date or date.today()
    p_dec = Decimal(principal_paise)
    daily_rate = (Decimal(apr_bps) / Decimal(10_000)) / Decimal(365)

    if apr_bps == 0:
        daily_debit_paise = int(
            (p_dec / Decimal(tenure_days)).to_integral_value(rounding=ROUND_HALF_UP)
        )
        daily_debit_paise = max(daily_debit_paise, 1)
    else:
        one_plus_r_pow_n = (Decimal(1) + daily_rate) ** tenure_days
        emi_dec = p_dec * (daily_rate * one_plus_r_pow_n) / (one_plus_r_pow_n - Decimal(1))
        daily_debit_paise = max(
            int(emi_dec.to_integral_value(rounding=ROUND_HALF_UP)),
            1,
        )

    remaining_principal = principal_paise
    schedule: list[ScheduleInstallment] = []

    for day_num in range(1, tenure_days + 1):
        due_dt = anchor_date + timedelta(days=day_num)
        if apr_bps == 0 or remaining_principal == 0:
            interest_paise = 0
        else:
            interest_paise = int(
                (Decimal(remaining_principal) * daily_rate).to_integral_value(
                    rounding=ROUND_HALF_UP
                )
            )

        if day_num < tenure_days:
            principal_for_day = max(min(daily_debit_paise - interest_paise, remaining_principal), 0)
        else:
            # Exact paisa remainder adjustment on final day guarantees SUM(principal) == principal_paise
            principal_for_day = remaining_principal

        remaining_principal -= principal_for_day
        schedule.append(
            ScheduleInstallment(
                day_number=day_num,
                due_date=due_dt,
                principal_due_paise=principal_for_day,
                interest_due_paise=interest_paise,
            )
        )

    if remaining_principal != 0:
        raise AssertionError(f"Unallocated principal remainder: {remaining_principal} paise")

    return AmortizationPlan(daily_debit_paise=daily_debit_paise, schedule=schedule)


def _get_or_create_account(
    cur: DictCursor,
    owner_type: Literal["LENDER_POOL", "BORROWER", "INTEREST_INCOME"],
    owner_id: str,
) -> str:
    cur.execute(
        """
        INSERT INTO accounts (owner_type, owner_id)
        VALUES (%s, %s)
        ON CONFLICT (owner_type, owner_id)
        DO UPDATE SET owner_id = EXCLUDED.owner_id
        RETURNING id;
        """,
        (owner_type, owner_id),
    )
    row = cur.fetchone()
    assert row is not None
    return str(row["id"])


def disburse_loan(
    borrower_id: str,
    principal_paise: int,
    apr_bps: int,
    tenure_days: int,
    pd_score: float,
    shap_reasons: Sequence[dict[str, Any]] | None = None,
    *,
    idempotency_key: str | None = None,
    start_date: date | None = None,
    conn: DictConnection | None = None,
) -> DisbursementReceipt:
    """Atomically create accounts, activate loan, post double-entry disbursement, and build schedule."""
    if not borrower_id or not borrower_id.strip():
        raise ValueError("borrower_id is required")

    daily_debit_paise, schedule = calculate_daily_installment_paise(
        principal_paise=principal_paise,
        apr_bps=apr_bps,
        tenure_days=tenure_days,
        start_date=start_date,
    )
    shap_payload = json.dumps(list(shap_reasons) if shap_reasons is not None else [])
    owns_conn = conn is None
    db_conn = conn if conn is not None else get_connection()

    try:
        with db_conn.transaction():
            with db_conn.cursor() as cur:
                if idempotency_key:
                    cur.execute(
                        """
                        SELECT transaction_group_id, amount_paise, account_id
                        FROM ledger_entries
                        WHERE idempotency_key = %s;
                        """,
                        (idempotency_key,),
                    )
                    existing_entry = cur.fetchone()
                    if existing_entry is not None:
                        cur.execute(
                            """
                            SELECT id, borrower_id, status, principal_paise, daily_debit_paise, tenure_days
                            FROM loans
                            WHERE borrower_id = %s
                            ORDER BY created_at DESC
                            LIMIT 1;
                            """,
                            (borrower_id,),
                        )
                        existing_loan = cur.fetchone()
                        if existing_loan is not None:
                            return DisbursementReceipt(
                                loan_id=str(existing_loan["id"]),
                                borrower_id=str(existing_loan["borrower_id"]),
                                status=str(existing_loan["status"]),
                                principal_paise=int(existing_loan["principal_paise"]),
                                daily_debit_paise=int(existing_loan["daily_debit_paise"]),
                                tenure_days=int(existing_loan["tenure_days"]),
                                transaction_group_id=str(existing_entry["transaction_group_id"]),
                                schedule_count=int(existing_loan["tenure_days"]),
                                duplicate=True,
                            )

                lender_account_id = _get_or_create_account(cur, "LENDER_POOL", "SYSTEM")
                _get_or_create_account(cur, "INTEREST_INCOME", "SYSTEM")
                borrower_account_id = _get_or_create_account(cur, "BORROWER", borrower_id.strip())

                cur.execute(
                    """
                    INSERT INTO loans (
                        borrower_id,
                        principal_paise,
                        apr_bps,
                        tenure_days,
                        daily_debit_paise,
                        pd_score,
                        shap_reasons,
                        status
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, CAST(%s AS jsonb), 'ACTIVE')
                    RETURNING id;
                    """,
                    (
                        borrower_id.strip(),
                        principal_paise,
                        apr_bps,
                        tenure_days,
                        daily_debit_paise,
                        round(float(pd_score), 4),
                        shap_payload,
                    ),
                )
                loan_row = cur.fetchone()
                assert loan_row is not None
                loan_id = str(loan_row["id"])

                txn_group_id = str(uuid.uuid4())
                base_idem = idempotency_key or f"disburse:{loan_id}"

                # Double-entry disbursement:
                # DEBIT  Borrower Receivable (+principal_paise)
                # CREDIT Lender Pool Capital (-principal_paise)
                cur.execute(
                    """
                    INSERT INTO ledger_entries (
                        transaction_group_id, idempotency_key, account_id, entry_type, amount_paise
                    )
                    VALUES
                        (%s, %s, %s, 'DEBIT', %s),
                        (%s, %s, %s, 'CREDIT', %s);
                    """,
                    (
                        txn_group_id,
                        base_idem,
                        borrower_account_id,
                        principal_paise,
                        txn_group_id,
                        f"{base_idem}#credit_pool",
                        lender_account_id,
                        principal_paise,
                    ),
                )

                cur.executemany(
                    """
                    INSERT INTO repayment_schedule (
                        loan_id, day_number, due_date, principal_due_paise, interest_due_paise, status, retry_count
                    )
                    VALUES (%s, %s, %s, %s, %s, 'PENDING', 0);
                    """,
                    [
                        (
                            loan_id,
                            item.day_number,
                            item.due_date,
                            item.principal_due_paise,
                            item.interest_due_paise,
                        )
                        for item in schedule
                    ],
                )

        return DisbursementReceipt(
            loan_id=loan_id,
            borrower_id=borrower_id.strip(),
            status="ACTIVE",
            principal_paise=principal_paise,
            daily_debit_paise=daily_debit_paise,
            tenure_days=tenure_days,
            transaction_group_id=txn_group_id,
            schedule_count=len(schedule),
            duplicate=False,
        )
    finally:
        if owns_conn:
            db_conn.close()


def _recompute_loan_status(cur: DictCursor, loan_id: str) -> str:
    """Derive canonical loan status from current repayment_schedule state under lock."""
    cur.execute(
        """
        SELECT
            COUNT(*) FILTER (WHERE status IN ('PENDING', 'FAILED_RETRY')) AS unpaid_count,
            COUNT(*) FILTER (WHERE status = 'FAILED_RETRY') AS failed_days,
            COALESCE(MAX(retry_count) FILTER (WHERE status = 'FAILED_RETRY'), 0) AS max_retries,
            COALESCE(SUM(retry_count) FILTER (WHERE status = 'FAILED_RETRY'), 0) AS total_failed_attempts
        FROM repayment_schedule
        WHERE loan_id = %s;
        """,
        (loan_id,),
    )
    agg = cur.fetchone()
    assert agg is not None

    unpaid_count = int(agg["unpaid_count"])
    failed_days = int(agg["failed_days"])
    max_retries = int(agg["max_retries"])
    total_failed_attempts = int(agg["total_failed_attempts"])

    if unpaid_count == 0:
        return "CLOSED"
    if failed_days == 0:
        return "ACTIVE"

    # Up to 3 missed days / daily retry sweeps remain in GRACE; > 3 transitions to OVERDUE
    effective_distress_days = max(failed_days, max_retries, total_failed_attempts)
    if effective_distress_days <= GRACE_MAX_DAYS:
        return "GRACE"
    return "OVERDUE"


def collect_daily_installment(
    loan_id: str,
    day_number: int | None = None,
    simulated_balance_paise: int = 0,
    idempotency_key: str = "",
    *,
    conn: DictConnection | None = None,
) -> CollectionReceipt:
    """Attempt daily micro-repayment collection with row locking, idempotency, and grace transitions.

    When `day_number` is None, atomically selects the next unpaid (`PENDING` or `FAILED_RETRY`)
    installment while holding the `FOR UPDATE` lock on `loans`.
    """
    if not idempotency_key or not idempotency_key.strip():
        raise ValueError("idempotency_key is required")
    if simulated_balance_paise < 0:
        raise ValueError("simulated_balance_paise must be >= 0")

    clean_key = idempotency_key.strip()
    owns_conn = conn is None
    db_conn = conn if conn is not None else get_connection()

    try:
        with db_conn.transaction():
            with db_conn.cursor() as cur:
                # 1. Lock parent loan row first (consistent lock hierarchy: loans -> repayment_schedule)
                cur.execute(
                    "SELECT id, borrower_id, status FROM loans WHERE id = %s FOR UPDATE;",
                    (loan_id,),
                )
                loan_row = cur.fetchone()
                if loan_row is None:
                    raise ValueError(f"Loan {loan_id} not found")

                # 2. Idempotency check BEFORE picking next unpaid day so concurrent threads
                # sharing an idempotency_key always return the original receipt cleanly.
                cur.execute(
                    """
                    SELECT transaction_group_id, amount_paise
                    FROM ledger_entries
                    WHERE idempotency_key = %s;
                    """,
                    (clean_key,),
                )
                existing_ledger = cur.fetchone()
                if existing_ledger is not None:
                    txn_grp = str(existing_ledger["transaction_group_id"])
                    if day_number is not None:
                        cur.execute(
                            """
                            SELECT day_number, principal_due_paise, interest_due_paise, status, retry_count
                            FROM repayment_schedule
                            WHERE loan_id = %s AND day_number = %s;
                            """,
                            (loan_id, day_number),
                        )
                    else:
                        cur.execute(
                            """
                            SELECT day_number, principal_due_paise, interest_due_paise, status, retry_count
                            FROM repayment_schedule
                            WHERE loan_id = %s AND status = 'PAID'
                            ORDER BY day_number DESC
                            LIMIT 1;
                            """,
                            (loan_id,),
                        )
                    dup_sched = cur.fetchone()
                    resolved_day = int(dup_sched["day_number"]) if dup_sched else (day_number or 1)
                    p_paid = int(dup_sched["principal_due_paise"]) if dup_sched else 0
                    i_paid = int(dup_sched["interest_due_paise"]) if dup_sched else 0
                    s_status = str(dup_sched["status"]) if dup_sched else "PAID"
                    r_count = int(dup_sched["retry_count"]) if dup_sched else 0
                    return CollectionReceipt(
                        loan_id=str(loan_row["id"]),
                        day_number=resolved_day,
                        idempotency_key=clean_key,
                        outcome="DUPLICATE",
                        loan_status=str(loan_row["status"]),
                        installment_status=s_status,
                        retry_count=r_count,
                        debited_paise=int(existing_ledger["amount_paise"]),
                        principal_paid_paise=p_paid,
                        interest_paid_paise=i_paid,
                        transaction_group_id=txn_grp,
                        duplicate=True,
                    )

                # 3. Lock target schedule row (explicit day_number or earliest unpaid day)
                if day_number is not None:
                    cur.execute(
                        """
                        SELECT id, day_number, principal_due_paise, interest_due_paise, status, retry_count
                        FROM repayment_schedule
                        WHERE loan_id = %s AND day_number = %s
                        FOR UPDATE;
                        """,
                        (loan_id, day_number),
                    )
                    sched_row = cur.fetchone()
                    if sched_row is None:
                        raise ValueError(f"Schedule day {day_number} not found for loan {loan_id}")
                else:
                    cur.execute(
                        """
                        SELECT id, day_number, principal_due_paise, interest_due_paise, status, retry_count
                        FROM repayment_schedule
                        WHERE loan_id = %s AND status IN ('PENDING', 'FAILED_RETRY')
                        ORDER BY day_number ASC
                        LIMIT 1
                        FOR UPDATE;
                        """,
                        (loan_id,),
                    )
                    sched_row = cur.fetchone()
                    if sched_row is None:
                        # All installments are already PAID / WAIVED
                        cur.execute(
                            """
                            SELECT id, day_number, principal_due_paise, interest_due_paise, status, retry_count
                            FROM repayment_schedule
                            WHERE loan_id = %s
                            ORDER BY day_number DESC
                            LIMIT 1;
                            """,
                            (loan_id,),
                        )
                        last_row = cur.fetchone()
                        if last_row is None:
                            raise ValueError(f"No repayment schedule found for loan {loan_id}")
                        return CollectionReceipt(
                            loan_id=str(loan_row["id"]),
                            day_number=int(last_row["day_number"]),
                            idempotency_key=clean_key,
                            outcome="ALREADY_PAID",
                            loan_status=str(loan_row["status"]),
                            installment_status=str(last_row["status"]),
                            retry_count=int(last_row["retry_count"]),
                            debited_paise=0,
                            principal_paid_paise=0,
                            interest_paid_paise=0,
                            transaction_group_id=None,
                            duplicate=True,
                        )

                day_number = int(sched_row["day_number"])

                if str(sched_row["status"]) == "PAID":
                    return CollectionReceipt(
                        loan_id=str(loan_row["id"]),
                        day_number=day_number,
                        idempotency_key=clean_key,
                        outcome="ALREADY_PAID",
                        loan_status=str(loan_row["status"]),
                        installment_status="PAID",
                        retry_count=int(sched_row["retry_count"]),
                        debited_paise=0,
                        principal_paid_paise=0,
                        interest_paid_paise=0,
                        transaction_group_id=None,
                        duplicate=True,
                    )

                principal_due = int(sched_row["principal_due_paise"])
                interest_due = int(sched_row["interest_due_paise"])
                total_due = principal_due + interest_due

                # 3A. Sufficient funds -> write balanced double-entry repayment & mark PAID
                if simulated_balance_paise >= total_due:
                    lender_account_id = _get_or_create_account(cur, "LENDER_POOL", "SYSTEM")
                    interest_account_id = _get_or_create_account(cur, "INTEREST_INCOME", "SYSTEM")
                    borrower_account_id = _get_or_create_account(
                        cur, "BORROWER", str(loan_row["borrower_id"])
                    )

                    txn_group_id = str(uuid.uuid4())
                    entries_to_insert: list[tuple[str, str, str, str, int]] = []

                    if total_due > 0:
                        entries_to_insert.append(
                            (txn_group_id, clean_key, lender_account_id, "DEBIT", total_due)
                        )
                    if principal_due > 0:
                        entries_to_insert.append(
                            (
                                txn_group_id,
                                f"{clean_key}#credit_borrower",
                                borrower_account_id,
                                "CREDIT",
                                principal_due,
                            )
                        )
                    if interest_due > 0:
                        entries_to_insert.append(
                            (
                                txn_group_id,
                                f"{clean_key}#credit_interest",
                                interest_account_id,
                                "CREDIT",
                                interest_due,
                            )
                        )

                    if entries_to_insert:
                        cur.executemany(
                            """
                            INSERT INTO ledger_entries (
                                transaction_group_id, idempotency_key, account_id, entry_type, amount_paise
                            )
                            VALUES (%s, %s, %s, %s, %s);
                            """,
                            entries_to_insert,
                        )

                    cur.execute(
                        """
                        UPDATE repayment_schedule
                        SET status = 'PAID'
                        WHERE id = %s;
                        """,
                        (sched_row["id"],),
                    )

                    new_loan_status = _recompute_loan_status(cur, loan_id)
                    cur.execute(
                        "UPDATE loans SET status = %s WHERE id = %s;",
                        (new_loan_status, loan_id),
                    )

                    return CollectionReceipt(
                        loan_id=str(loan_row["id"]),
                        day_number=day_number,
                        idempotency_key=clean_key,
                        outcome="PAID",
                        loan_status=new_loan_status,
                        installment_status="PAID",
                        retry_count=int(sched_row["retry_count"]),
                        debited_paise=total_due,
                        principal_paid_paise=principal_due,
                        interest_paid_paise=interest_due,
                        transaction_group_id=txn_group_id,
                        duplicate=False,
                    )

                # 3B. Insufficient balance -> FAILED_RETRY, transition loan GRACE (<=3d) -> OVERDUE (>3d)
                new_retry_count = int(sched_row["retry_count"]) + 1
                cur.execute(
                    """
                    UPDATE repayment_schedule
                    SET status = 'FAILED_RETRY',
                        retry_count = %s
                    WHERE id = %s;
                    """,
                    (new_retry_count, sched_row["id"]),
                )

                new_loan_status = _recompute_loan_status(cur, loan_id)
                cur.execute(
                    "UPDATE loans SET status = %s WHERE id = %s;",
                    (new_loan_status, loan_id),
                )

                return CollectionReceipt(
                    loan_id=str(loan_row["id"]),
                    day_number=day_number,
                    idempotency_key=clean_key,
                    outcome="INSUFFICIENT_FUNDS",
                    loan_status=new_loan_status,
                    installment_status="FAILED_RETRY",
                    retry_count=new_retry_count,
                    debited_paise=0,
                    principal_paid_paise=0,
                    interest_paid_paise=0,
                    transaction_group_id=None,
                    duplicate=False,
                )
    finally:
        if owns_conn:
            db_conn.close()


def audit_ledger(*, conn: DictConnection | None = None) -> LedgerAuditResult:
    """Verify SUM(DEBIT) == SUM(CREDIT) globally and across every transaction_group_id."""
    owns_conn = conn is None
    db_conn = conn if conn is not None else get_connection()

    try:
        with db_conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    COUNT(*) AS entry_count,
                    COUNT(DISTINCT transaction_group_id) AS group_count,
                    COALESCE(SUM(CASE WHEN entry_type = 'DEBIT' THEN amount_paise ELSE 0 END), 0) AS total_debit,
                    COALESCE(SUM(CASE WHEN entry_type = 'CREDIT' THEN amount_paise ELSE 0 END), 0) AS total_credit
                FROM ledger_entries;
                """
            )
            totals = cur.fetchone()
            assert totals is not None

            cur.execute(
                """
                SELECT
                    transaction_group_id::text AS transaction_group_id,
                    COALESCE(SUM(CASE WHEN entry_type = 'DEBIT' THEN amount_paise ELSE 0 END), 0) AS debit_paise,
                    COALESCE(SUM(CASE WHEN entry_type = 'CREDIT' THEN amount_paise ELSE 0 END), 0) AS credit_paise
                FROM ledger_entries
                GROUP BY transaction_group_id
                HAVING COALESCE(SUM(CASE WHEN entry_type = 'DEBIT' THEN amount_paise ELSE 0 END), 0)
                    <> COALESCE(SUM(CASE WHEN entry_type = 'CREDIT' THEN amount_paise ELSE 0 END), 0)
                ORDER BY transaction_group_id;
                """
            )
            imbalanced = [
                {
                    "transaction_group_id": str(row["transaction_group_id"]),
                    "debit_paise": int(row["debit_paise"]),
                    "credit_paise": int(row["credit_paise"]),
                }
                for row in cur.fetchall()
            ]

            total_debit = int(totals["total_debit"])
            total_credit = int(totals["total_credit"])
            is_balanced = (total_debit == total_credit) and (len(imbalanced) == 0)

            return LedgerAuditResult(
                is_balanced=is_balanced,
                total_debit_paise=total_debit,
                total_credit_paise=total_credit,
                transaction_group_count=int(totals["group_count"]),
                entry_count=int(totals["entry_count"]),
                imbalanced_groups=imbalanced,
            )
    finally:
        if owns_conn:
            db_conn.close()
