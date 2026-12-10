"""Unit tests for Phase 1 UPI CSV parser and cash-flow feature extraction."""

from __future__ import annotations

from pathlib import Path

from app.adapters.upi_parser import (
    CashFlowFeatures,
    UPITransaction,
    extract_cashflow_features,
    parse_csv_to_transactions,
)

DATA_DIR = Path(__file__).resolve().parents[1] / "data"


def test_parse_csv_paise_and_inr_columns() -> None:
    csv_bytes = (
        b"txn_id,timestamp,direction,amount_inr,counterparty,status,balance_after_inr\n"
        b"T1,2026-12-01T09:00:00,CR,1050.55,SWIGGY PAYOUT,SUCCESS,5050.55\n"
        b"T2,2026-12-01T18:30:00,DR,250.05,HPCL FUEL,SUCCESS,4800.50\n"
    )
    txns = parse_csv_to_transactions(csv_bytes)
    assert len(txns) == 2
    assert isinstance(txns[0], UPITransaction)
    assert txns[0].amount_paise == 105055
    assert txns[0].balance_after_paise == 505055
    assert txns[0].direction == "CREDIT"
    assert txns[1].amount_paise == 25005
    assert txns[1].balance_after_paise == 480050
    assert txns[1].direction == "DEBIT"


def test_extract_features_on_generated_samples() -> None:
    consistent = extract_cashflow_features(
        parse_csv_to_transactions((DATA_DIR / "consistent_rider.csv").read_bytes())
    )
    volatile = extract_cashflow_features(
        parse_csv_to_transactions((DATA_DIR / "volatile_driver.csv").read_bytes())
    )
    bounce_risk = extract_cashflow_features(
        parse_csv_to_transactions((DATA_DIR / "high_bounce_risk.csv").read_bytes())
    )
    new_worker = extract_cashflow_features(
        parse_csv_to_transactions((DATA_DIR / "new_worker.csv").read_bytes())
    )

    assert isinstance(consistent, CashFlowFeatures)
    assert consistent.bounce_count_90d == 0
    assert consistent.active_earning_days_30d >= 24
    assert consistent.income_cv < volatile.income_cv

    assert bounce_risk.bounce_count_90d >= 5
    assert bounce_risk.min_eod_balance_paise < consistent.min_eod_balance_paise
    assert bounce_risk.fixed_outflow_ratio > consistent.fixed_outflow_ratio

    assert new_worker.bounce_count_90d == 0
    assert new_worker.active_earning_days_30d < consistent.active_earning_days_30d
