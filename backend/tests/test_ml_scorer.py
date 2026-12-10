"""Unit tests for Phase 2 ML underwriting model and SHAP scorer."""

from __future__ import annotations

from pathlib import Path

import joblib

from app.adapters.upi_parser import extract_cashflow_features, parse_csv_to_transactions
from ml.scorer import PD_APPROVAL_THRESHOLD, ScoringResult, score_worker_cashflow
from ml.train import DEFAULT_MODEL_PATH, FEATURE_COLUMNS

DATA_DIR = Path(__file__).resolve().parents[1] / "data"


def test_model_artifact_contains_expected_keys() -> None:
    assert DEFAULT_MODEL_PATH.exists(), "Expected backend/ml/model.joblib to exist"
    artifact = joblib.load(DEFAULT_MODEL_PATH)
    assert artifact["features"] == FEATURE_COLUMNS
    assert artifact["metrics"]["roc_auc"] > 0.80
    assert artifact["metrics"]["pr_auc"] > 0.25


def test_scorer_differentiates_worker_personas() -> None:
    def _score_file(filename: str, amount_paise: int = 5000_00) -> ScoringResult:
        txns = parse_csv_to_transactions((DATA_DIR / filename).read_bytes())
        features = extract_cashflow_features(txns)
        return score_worker_cashflow(features, requested_amount_paise=amount_paise)

    consistent = _score_file("consistent_rider.csv")
    volatile = _score_file("volatile_driver.csv")
    high_bounce = _score_file("high_bounce_risk.csv")
    new_worker = _score_file("new_worker.csv")

    for res in (consistent, volatile, high_bounce, new_worker):
        assert 0.0 <= res.pd_score <= 1.0
        assert res.approved is (res.pd_score < PD_APPROVAL_THRESHOLD)
        assert len(res.top_shap_drivers) == 3

    # Risk ordering assertions
    assert consistent.approved is True
    assert consistent.pd_score < volatile.pd_score < high_bounce.pd_score
    assert high_bounce.approved is False
    assert high_bounce.max_limit_paise == 0
    assert consistent.max_limit_paise > volatile.max_limit_paise
