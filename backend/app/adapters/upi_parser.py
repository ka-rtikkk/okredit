"""UPI transaction CSV/JSON models, parser, and 90-day cash-flow feature extractor.

All monetary quantities are stored strictly as integer paise (1 INR = 100 paise)
to prevent floating-point rounding drift across underwriting and ledger operations.
"""

from __future__ import annotations

import csv
import io
import math
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

FIXED_OBLIGATION_KEYWORDS: tuple[str, ...] = (
    "RENT",
    "EMI",
    "LOAN",
    "FINANCE",
    "BAJAJ",
    "MUTHOOT",
    "MANAPPURAM",
    "KREDITBEE",
    "NAVI",
    "INSURANCE",
    "LIC",
    "ELECTRICITY",
    "BESCOM",
    "TATA POWER",
    "WATER BILL",
    "GAS BILL",
    "AIRTEL",
    "JIO",
    "VI ",
    "VODAFONE",
    "BROADBAND",
    "MANDATE",
    "NACH",
    "AUTOPAY",
    "ECS",
)

BOUNCE_KEYWORDS: tuple[str, ...] = (
    "BOUNCE",
    "INSUFFICIENT",
    "NACH",
    "MANDATE",
    "AUTOPAY",
    "ECS",
    "EMI",
    "RETURN",
)


def _inr_str_to_paise(raw_value: str | int | float | Decimal) -> int:
    """Safely convert a decimal INR value (e.g. '450.75') into integer paise."""
    dec = Decimal(str(raw_value).strip().replace(",", ""))
    paise = (dec * Decimal("100")).to_integral_value(rounding=ROUND_HALF_UP)
    return int(paise)


class UPITransaction(BaseModel):
    """Normalized single UPI / bank ledger transaction stored in integer paise."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    txn_id: str = Field(..., min_length=1, description="Unique transaction identifier")
    timestamp: datetime = Field(..., description="ISO-8601 transaction timestamp")
    direction: Literal["CREDIT", "DEBIT"] = Field(
        ..., description="Cash-flow direction relative to the worker's account"
    )
    amount_paise: int = Field(
        ..., ge=0, description="Transaction amount in integer paise (1 INR = 100 paise)"
    )
    counterparty: str = Field(
        default="UNKNOWN", description="Merchant, platform, or peer counterparty name/VPA"
    )
    category: str | None = Field(
        default=None,
        description="Optional category tag (e.g. GIG_PAYOUT, FIXED_OBLIGATION, LIVING_EXPENSE, BOUNCE)",
    )
    status: Literal["SUCCESS", "FAILED", "BOUNCED"] = Field(
        default="SUCCESS", description="Settlement outcome of the transaction"
    )
    balance_after_paise: int = Field(
        ..., description="Account running balance after this event in integer paise"
    )
    narration: str | None = Field(
        default=None, description="Raw UPI/bank remark or mandate reference"
    )

    @field_validator("direction", mode="before")
    @classmethod
    def _normalize_direction(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("direction must be a string")
        normalized = value.strip().upper()
        if normalized in {"CR", "CREDIT", "IN", "INFLOW"}:
            return "CREDIT"
        if normalized in {"DR", "DEBIT", "OUT", "OUTFLOW"}:
            return "DEBIT"
        return normalized

    @field_validator("status", mode="before")
    @classmethod
    def _normalize_status(cls, value: object) -> str:
        if value is None or (isinstance(value, str) and not value.strip()):
            return "SUCCESS"
        if not isinstance(value, str):
            raise ValueError("status must be a string")
        normalized = value.strip().upper()
        if normalized in {"OK", "COMPLETED", "SETTLED", "SUCCESS"}:
            return "SUCCESS"
        if normalized in {"BOUNCE", "BOUNCED", "DISHONOURED", "RETURNED", "NSF"}:
            return "BOUNCED"
        if normalized in {"FAIL", "FAILED", "DECLINED", "REJECTED"}:
            return "FAILED"
        return normalized


class CashFlowFeatures(BaseModel):
    """Underwriting cash-flow feature vector extracted from a 90-day UPI ledger."""

    avg_monthly_inflow_paise: int = Field(
        ..., ge=0, description="30-day normalized average inflow in integer paise"
    )
    avg_daily_inflow_paise: int = Field(
        ..., ge=0, description="Calendar-day average inflow across window in integer paise"
    )
    active_earning_days_30d: int = Field(
        ..., ge=0, le=30, description="Distinct calendar days with credit inflow in trailing 30d"
    )
    income_cv: float = Field(
        ..., ge=0.0, description="Coefficient of variation (std / mean) of daily inflows"
    )
    fixed_outflow_ratio: float = Field(
        ..., ge=0.0, description="Ratio of fixed obligation outflows to total inflows over window"
    )
    min_eod_balance_paise: int = Field(
        ..., description="Lowest end-of-day account balance across the 90-day window in paise"
    )
    bounce_count_90d: int = Field(
        ..., ge=0, description="Count of bounced mandates / insufficient-fund failures in trailing 90d"
    )


def _pick_first(row: dict[str, str], keys: Sequence[str]) -> str | None:
    for key in keys:
        val = row.get(key)
        if val is not None and val.strip() != "":
            return val.strip()
    return None


def parse_csv_to_transactions(csv_bytes: bytes | str) -> list[UPITransaction]:
    """Parse raw CSV bytes (or UTF-8 text) into a chronologically sorted list of UPITransaction.

    Supports both integer paise columns (`amount_paise`, `balance_after_paise`)
    and decimal INR columns (`amount_inr`/`amount`, `balance_after_inr`/`balance`).
    """
    if isinstance(csv_bytes, bytes):
        text = csv_bytes.decode("utf-8-sig")
    elif isinstance(csv_bytes, str):
        text = csv_bytes.lstrip("\ufeff")
    else:
        raise TypeError(f"Expected bytes or str, got {type(csv_bytes).__name__}")

    if not text.strip():
        return []

    reader = csv.DictReader(io.StringIO(text))
    transactions: list[tuple[int, UPITransaction]] = []

    for idx, raw_row in enumerate(reader, start=1):
        # Normalize header casing & whitespace
        row = {
            (k.strip().lower() if isinstance(k, str) else ""): (v.strip() if isinstance(v, str) else "")
            for k, v in raw_row.items()
            if k is not None
        }
        if not any(row.values()):
            continue

        txn_id = _pick_first(row, ("txn_id", "transaction_id", "id", "utr")) or f"TXN-{idx:06d}"
        ts_raw = _pick_first(row, ("timestamp", "txn_timestamp", "datetime", "date"))
        if ts_raw is None:
            raise ValueError(f"Row {idx}: missing timestamp/date column")

        direction = _pick_first(row, ("direction", "type", "txn_type", "dr_cr"))
        if direction is None:
            raise ValueError(f"Row {idx}: missing direction/type column")

        amount_paise_raw = _pick_first(row, ("amount_paise",))
        if amount_paise_raw is not None:
            amount_paise = int(Decimal(amount_paise_raw.replace(",", "")))
        else:
            amount_inr_raw = _pick_first(row, ("amount_inr", "amount"))
            if amount_inr_raw is None:
                raise ValueError(f"Row {idx}: missing amount_paise or amount_inr/amount column")
            amount_paise = _inr_str_to_paise(amount_inr_raw)

        balance_paise_raw = _pick_first(row, ("balance_after_paise", "closing_balance_paise"))
        if balance_paise_raw is not None:
            balance_after_paise = int(Decimal(balance_paise_raw.replace(",", "")))
        else:
            balance_inr_raw = _pick_first(
                row, ("balance_after_inr", "balance_after", "closing_balance", "balance")
            )
            if balance_inr_raw is None:
                raise ValueError(
                    f"Row {idx}: missing balance_after_paise or balance_after_inr/balance column"
                )
            balance_after_paise = _inr_str_to_paise(balance_inr_raw)

        counterparty = (
            _pick_first(row, ("counterparty", "merchant", "payee", "party", "vpa")) or "UNKNOWN"
        )
        category = _pick_first(row, ("category", "tag"))
        status = _pick_first(row, ("status", "txn_status")) or "SUCCESS"
        narration = _pick_first(row, ("narration", "description", "remarks", "note"))

        txn = UPITransaction(
            txn_id=txn_id,
            timestamp=ts_raw,
            direction=direction,
            amount_paise=amount_paise,
            counterparty=counterparty,
            category=category,
            status=status,
            balance_after_paise=balance_after_paise,
            narration=narration,
        )
        transactions.append((idx, txn))

    # Stable chronological sort preserving original CSV order for identical timestamps
    transactions.sort(key=lambda item: (item[1].timestamp, item[0]))
    return [txn for _, txn in transactions]


def _is_fixed_obligation(txn: UPITransaction) -> bool:
    if txn.direction != "DEBIT" or txn.status != "SUCCESS":
        return False
    if txn.category and txn.category.strip().upper() in {
        "FIXED_OBLIGATION",
        "FIXED",
        "RENT",
        "EMI",
        "UTILITY",
        "LOAN_REPAYMENT",
    }:
        return True
    if txn.category and txn.category.strip().upper() in {
        "LIVING_EXPENSE",
        "FUEL",
        "FOOD",
        "GROCERY",
        "PEER_TRANSFER",
        "PENALTY",
        "FEE",
    }:
        return False
    haystack = f"{txn.counterparty} {txn.narration or ''}".upper()
    return any(keyword in haystack for keyword in FIXED_OBLIGATION_KEYWORDS)


def _is_bounce_event(txn: UPITransaction) -> bool:
    if txn.status == "BOUNCED":
        return True
    if txn.category and txn.category.strip().upper() == "BOUNCE":
        return True
    if txn.status == "FAILED" and txn.direction == "DEBIT":
        haystack = f"{txn.counterparty} {txn.narration or ''}".upper()
        return any(keyword in haystack for keyword in BOUNCE_KEYWORDS)
    return False


def _is_earning_inflow(txn: UPITransaction) -> bool:
    if txn.direction != "CREDIT" or txn.status != "SUCCESS" or txn.amount_paise <= 0:
        return False
    if txn.category and txn.category.strip().upper() in {"REFUND", "REVERSAL", "OPENING_BALANCE"}:
        return False
    return True


def extract_cashflow_features(txns: Sequence[UPITransaction]) -> CashFlowFeatures:
    """Compute core 90-day underwriting cash-flow metrics from normalized UPI transactions."""
    if not txns:
        return CashFlowFeatures(
            avg_monthly_inflow_paise=0,
            avg_daily_inflow_paise=0,
            active_earning_days_30d=0,
            income_cv=0.0,
            fixed_outflow_ratio=0.0,
            min_eod_balance_paise=0,
            bounce_count_90d=0,
        )

    ordered = sorted(enumerate(txns), key=lambda item: (item[1].timestamp, item[0]))
    sorted_txns = [t for _, t in ordered]

    end_date: date = sorted_txns[-1].timestamp.date()
    window_90d_start: date = end_date - timedelta(days=89)
    window_30d_start: date = end_date - timedelta(days=29)

    prior_txns = [t for t in sorted_txns if t.timestamp.date() < window_90d_start]
    txns_90d = [t for t in sorted_txns if window_90d_start <= t.timestamp.date() <= end_date]
    if not txns_90d:
        return CashFlowFeatures(
            avg_monthly_inflow_paise=0,
            avg_daily_inflow_paise=0,
            active_earning_days_30d=0,
            income_cv=0.0,
            fixed_outflow_ratio=0.0,
            min_eod_balance_paise=0,
            bounce_count_90d=0,
        )

    first_observed_date: date = window_90d_start if prior_txns else txns_90d[0].timestamp.date()
    span_days: int = max((end_date - first_observed_date).days + 1, 1)

    # Daily inflows across every calendar day in the observed window (up to 90 days)
    daily_inflows: dict[date, int] = {
        first_observed_date + timedelta(days=offset): 0 for offset in range(span_days)
    }
    earning_days_30d: set[date] = set()
    total_inflow_paise = 0
    fixed_outflow_paise = 0
    bounce_count_90d = 0
    eod_balances: dict[date, int] = {}
    if prior_txns:
        eod_balances[window_90d_start] = prior_txns[-1].balance_after_paise

    for txn in txns_90d:
        txn_day = txn.timestamp.date()
        # Running chronological order ensures the final assignment per date is the EOD balance
        eod_balances[txn_day] = txn.balance_after_paise

        if _is_earning_inflow(txn):
            total_inflow_paise += txn.amount_paise
            daily_inflows[txn_day] = daily_inflows.get(txn_day, 0) + txn.amount_paise
            if txn_day >= window_30d_start:
                earning_days_30d.add(txn_day)

        if _is_fixed_obligation(txn):
            fixed_outflow_paise += txn.amount_paise

        if _is_bounce_event(txn):
            bounce_count_90d += 1

    avg_daily_inflow_paise = int(round(total_inflow_paise / span_days))
    avg_monthly_inflow_paise = int(round(total_inflow_paise * 30.0 / span_days))

    inflow_series = list(daily_inflows.values())
    mean_daily = total_inflow_paise / span_days
    if mean_daily > 0.0 and len(inflow_series) > 1:
        variance = sum((x - mean_daily) ** 2 for x in inflow_series) / len(inflow_series)
        income_cv = round(math.sqrt(variance) / mean_daily, 4)
    else:
        income_cv = 0.0

    if total_inflow_paise > 0:
        fixed_outflow_ratio = round(fixed_outflow_paise / total_inflow_paise, 4)
    else:
        fixed_outflow_ratio = 0.0

    min_eod_balance_paise = min(eod_balances.values()) if eod_balances else 0

    return CashFlowFeatures(
        avg_monthly_inflow_paise=avg_monthly_inflow_paise,
        avg_daily_inflow_paise=avg_daily_inflow_paise,
        active_earning_days_30d=len(earning_days_30d),
        income_cv=income_cv,
        fixed_outflow_ratio=fixed_outflow_ratio,
        min_eod_balance_paise=min_eod_balance_paise,
        bounce_count_90d=bounce_count_90d,
    )
