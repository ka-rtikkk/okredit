"""Cash-flow underwriting scorer and TreeSHAP explainability engine for Okredit.

Maps 90-day UPI `CashFlowFeatures` + `requested_amount_paise` into the 5 credit model
features, evaluates calibrated Probability of Default (`pd_score`), determines approval
(`pd_score < 0.18`), computes model-consistent `max_limit_paise`, and extracts the top 3
SHAP feature drivers.
"""

from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import joblib
import numpy as np
import pandas as pd
import shap
from pydantic import BaseModel, Field

ML_DIR = Path(__file__).resolve().parent
BACKEND_DIR = ML_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.adapters.upi_parser import (  # noqa: E402
    CashFlowFeatures,
    extract_cashflow_features,
    parse_csv_to_transactions,
)
from ml.train import DEFAULT_MODEL_PATH, FEATURE_COLUMNS, clean_features  # noqa: E402

PD_APPROVAL_THRESHOLD: float = 0.18
MIN_LOAN_TICKET_PAISE: int = 500_00       # INR 500.00 minimum micro-advance
LOAN_STEP_PAISE: int = 100_00             # INR 100.00 limit step granularity
HARD_MAX_LIMIT_PAISE: int = 30_000_00     # INR 30,000.00 micro-credit ceiling
INR_TO_MODEL_INCOME_DIVISOR: float = 4.5  # PPP alignment to Give Me Some Credit income scale

FEATURE_SIGNAL_LABELS: dict[str, str] = {
    "RevolvingUtilizationOfUnsecuredLines": "Liquidity & Credit Line Utilization",
    "DebtRatio": "Fixed Outflow & Repayment Burden",
    "MonthlyIncome": "Stability-Adjusted Monthly Inflow",
    "NumberOfTime30-59DaysPastDueNotWorse": "Early Payment Friction (90d Bounces)",
    "NumberOfTimes90DaysLate": "Severe/Repeated Mandate Bounces (90d)",
}


class SHAPDriver(BaseModel):
    """Single SHAP feature attribution explaining an underwriting PD score."""

    feature: str = Field(..., description="Underlying credit model feature name")
    cashflow_signal: str = Field(..., description="Mapped UPI cash-flow risk concept")
    feature_value: float = Field(..., description="Mapped numeric value fed to LightGBM")
    shap_value: float = Field(
        ..., description="TreeSHAP log-odds contribution (+ increases PD, - lowers PD)"
    )
    direction: Literal["INCREASES_RISK", "DECREASES_RISK"] = Field(
        ..., description="Whether this driver pushes PD upward or downward"
    )
    reason: str = Field(..., description="Human-readable underwriting explanation")


class ScoringResult(BaseModel):
    """Complete underwriting output for a gig worker's loan request."""

    pd_score: float = Field(..., ge=0.0, le=1.0, description="Calibrated Probability of Default")
    approved: bool = Field(..., description="True when pd_score < 0.18")
    requested_amount_paise: int = Field(..., ge=0, description="Requested loan amount in paise")
    max_limit_paise: int = Field(
        ..., ge=0, description="Maximum approved micro-credit limit in integer paise"
    )
    mapped_features: dict[str, float] = Field(
        ..., description="The 5 credit features mapped from UPI CashFlowFeatures"
    )
    top_shap_drivers: list[SHAPDriver] = Field(
        ..., description="Top 3 SHAP feature drivers ranked by absolute impact"
    )


def map_cashflow_to_model_features(
    features: CashFlowFeatures,
    requested_amount_paise: int,
) -> dict[str, float]:
    """Deterministically map 90-day UPI CashFlowFeatures + request amount to the 5 model features."""
    if requested_amount_paise < 0:
        raise ValueError("requested_amount_paise must be non-negative")

    # 1. RevolvingUtilizationOfUnsecuredLines:
    # Ratio of requested advance against short-term free cash-flow + EOD liquidity reserve,
    # plus baseline liquidity drawdown stress when minimum EOD balance is depleted.
    clamped_fixed_ratio = min(max(features.fixed_outflow_ratio, 0.0), 0.95)
    net_monthly_paise = max(
        features.avg_monthly_inflow_paise * (1.0 - clamped_fixed_ratio),
        500_00,
    )
    buffer_paise = max(features.min_eod_balance_paise, 0)
    unsecured_capacity_paise = max(0.35 * net_monthly_paise + 0.50 * buffer_paise, 1000_00)

    inflow_anchor = max(features.avg_monthly_inflow_paise, 1000_00)
    buffer_coverage = min(max(buffer_paise / (0.20 * inflow_anchor), 0.0), 1.0)
    baseline_liquidity_stress = 0.35 * (1.0 - buffer_coverage)
    revolving_utilization = min(
        (requested_amount_paise / unsecured_capacity_paise) + baseline_liquidity_stress,
        5.0,
    )

    # 2. DebtRatio:
    # Existing fixed outflow ratio + projected monthly installment over a 3-month (90d) tenor.
    monthly_installment_paise = requested_amount_paise / 3.0
    projected_repayment_ratio = monthly_installment_paise / max(
        features.avg_monthly_inflow_paise, 500_00
    )
    debt_ratio = min(features.fixed_outflow_ratio + projected_repayment_ratio, 5.0)

    # 3. MonthlyIncome:
    # PPP-aligned monthly inflow discounted by active-day consistency and daily income volatility.
    avg_monthly_inr = features.avg_monthly_inflow_paise / 100.0
    consistency_factor = min(max(features.active_earning_days_30d / 24.0, 0.35), 1.10)
    stability_factor = 1.0 / (1.0 + 0.30 * features.income_cv)
    monthly_income = (
        (avg_monthly_inr / INR_TO_MODEL_INCOME_DIVISOR) * consistency_factor * stability_factor
    )

    # 4 & 5. Delinquency proxies from 90-day UPI/NACH bounce behavior:
    # 0 bounces -> (0, 0); 1-2 bounces -> early friction only; 3+ bounces -> severe late counts.
    bounces = max(features.bounce_count_90d, 0)
    past_due_30_59 = float(min(bounces, 4))
    late_90_days = float(max(0, (bounces - 2 + 1) // 2)) if bounces >= 3 else 0.0

    return {
        "RevolvingUtilizationOfUnsecuredLines": round(float(revolving_utilization), 6),
        "DebtRatio": round(float(debt_ratio), 6),
        "MonthlyIncome": round(float(monthly_income), 2),
        "NumberOfTime30-59DaysPastDueNotWorse": past_due_30_59,
        "NumberOfTimes90DaysLate": late_90_days,
    }


@lru_cache(maxsize=2)
def _load_bundle(model_path_str: str) -> tuple[dict[str, Any], shap.TreeExplainer]:
    path = Path(model_path_str)
    if not path.exists():
        raise FileNotFoundError(
            f"Trained model artifact not found at {path}. Run `backend/ml/train.py` first."
        )
    artifact: dict[str, Any] = joblib.load(path)
    explainer = shap.TreeExplainer(artifact["base_estimator"])
    return artifact, explainer


def _predict_pd_for_amount(
    features: CashFlowFeatures,
    amount_paise: int,
    artifact: dict[str, Any],
) -> tuple[float, pd.DataFrame, dict[str, float]]:
    mapped = map_cashflow_to_model_features(features, amount_paise)
    feature_cols: list[str] = artifact["features"]
    raw_df = pd.DataFrame([mapped], columns=feature_cols)
    clean_df = clean_features(raw_df, artifact["cleaning_stats"])
    pd_prob = float(artifact["model"].predict_proba(clean_df)[0, 1])
    return pd_prob, clean_df, mapped


def _compute_max_limit_paise(
    features: CashFlowFeatures,
    artifact: dict[str, Any],
    threshold: float = PD_APPROVAL_THRESHOLD,
) -> int:
    """Binary-search the highest loan limit (in INR 100 steps) keeping calibrated PD < threshold."""
    if features.avg_monthly_inflow_paise < MIN_LOAN_TICKET_PAISE:
        return 0

    # Policy ceiling: up to 80% of 30-day gross inflow, scaled by active-day tenure, capped at INR 30k
    tenure_scale = min(max(features.active_earning_days_30d / 22.0, 0.35), 1.0)
    policy_ceiling = min(
        int(features.avg_monthly_inflow_paise * 0.80 * tenure_scale),
        HARD_MAX_LIMIT_PAISE,
    )
    high_steps = policy_ceiling // LOAN_STEP_PAISE
    min_steps = MIN_LOAN_TICKET_PAISE // LOAN_STEP_PAISE
    if high_steps < min_steps:
        return 0

    min_pd, _, _ = _predict_pd_for_amount(features, MIN_LOAN_TICKET_PAISE, artifact)
    if min_pd >= threshold:
        return 0

    low = min_steps
    high = high_steps
    best_steps = min_steps
    while low <= high:
        mid = (low + high) // 2
        candidate_paise = mid * LOAN_STEP_PAISE
        cand_pd, _, _ = _predict_pd_for_amount(features, candidate_paise, artifact)
        if cand_pd < threshold:
            best_steps = mid
            low = mid + 1
        else:
            high = mid - 1

    return best_steps * LOAN_STEP_PAISE


def _format_shap_reason(
    feature_name: str,
    feature_val: float,
    shap_val: float,
    cf: CashFlowFeatures,
) -> str:
    increases = shap_val > 0
    action = "increases default risk" if increases else "reduces default risk"

    if feature_name == "RevolvingUtilizationOfUnsecuredLines":
        min_eod_inr = cf.min_eod_balance_paise / 100.0
        return (
            f"Credit & buffer utilization ({feature_val:.2f}x; min EOD INR {min_eod_inr:,.0f}) "
            f"{action} (SHAP {shap_val:+.3f})"
        )
    if feature_name == "DebtRatio":
        return (
            f"Total debt & fixed-obligation ratio ({feature_val:.1%}; base fixed {cf.fixed_outflow_ratio:.1%}) "
            f"{action} (SHAP {shap_val:+.3f})"
        )
    if feature_name == "MonthlyIncome":
        monthly_inr = cf.avg_monthly_inflow_paise / 100.0
        return (
            f"Reliability-adjusted income ({feature_val:,.0f} from INR {monthly_inr:,.0f}/mo, "
            f"{cf.active_earning_days_30d}d active, CV {cf.income_cv:.2f}) {action} (SHAP {shap_val:+.3f})"
        )
    if feature_name == "NumberOfTime30-59DaysPastDueNotWorse":
        return (
            f"Short-term bounce friction ({int(feature_val)} proxy from {cf.bounce_count_90d} bounces in 90d) "
            f"{action} (SHAP {shap_val:+.3f})"
        )
    if feature_name == "NumberOfTimes90DaysLate":
        return (
            f"Severe/chronic bounce count ({int(feature_val)} proxy from {cf.bounce_count_90d} bounces in 90d) "
            f"{action} (SHAP {shap_val:+.3f})"
        )
    return f"{feature_name}={feature_val:.3f} {action} (SHAP {shap_val:+.3f})"


def score_worker_cashflow(
    features: CashFlowFeatures,
    requested_amount_paise: int = 5000_00,
    model_path: Path = DEFAULT_MODEL_PATH,
) -> ScoringResult:
    """Score a gig worker's CashFlowFeatures and return PD, approval, limit, and top 3 SHAP drivers."""
    artifact, explainer = _load_bundle(str(model_path.resolve()))
    threshold = float(artifact.get("pd_approval_threshold", PD_APPROVAL_THRESHOLD))

    pd_score, clean_df, mapped = _predict_pd_for_amount(features, requested_amount_paise, artifact)
    max_limit_paise = _compute_max_limit_paise(features, artifact, threshold=threshold)
    approved = bool(pd_score < threshold)

    explanation = explainer(clean_df)
    arr = np.asarray(explanation.values, dtype=float)
    if arr.ndim == 3:
        shap_row = arr[0, :, 1]
    elif arr.ndim == 2:
        shap_row = arr[0]
    else:
        shap_row = arr.ravel()

    feature_cols: list[str] = artifact["features"]
    drivers: list[SHAPDriver] = []
    for col, shap_val in zip(feature_cols, shap_row, strict=True):
        f_val = float(clean_df.iloc[0][col])
        s_val = float(shap_val)
        direction: Literal["INCREASES_RISK", "DECREASES_RISK"] = (
            "INCREASES_RISK" if s_val >= 0.0 else "DECREASES_RISK"
        )
        drivers.append(
            SHAPDriver(
                feature=col,
                cashflow_signal=FEATURE_SIGNAL_LABELS.get(col, col),
                feature_value=round(f_val, 4),
                shap_value=round(s_val, 4),
                direction=direction,
                reason=_format_shap_reason(col, f_val, s_val, features),
            )
        )

    drivers.sort(key=lambda d: abs(d.shap_value), reverse=True)
    top_3 = drivers[:3]

    return ScoringResult(
        pd_score=round(pd_score, 4),
        approved=approved,
        requested_amount_paise=requested_amount_paise,
        max_limit_paise=max_limit_paise,
        mapped_features=mapped,
        top_shap_drivers=top_3,
    )


def evaluate_sample_csvs(requested_amount_paise: int = 3500_00) -> dict[str, ScoringResult]:
    """Evaluate all 4 generated gig-worker sample CSVs and print underwriting decisions."""
    data_dir = BACKEND_DIR / "data"
    sample_files = [
        "consistent_rider.csv",
        "volatile_driver.csv",
        "high_bounce_risk.csv",
        "new_worker.csv",
    ]

    print(
        f"Evaluating 4 gig-worker personas for requested micro-advance: "
        f"INR {requested_amount_paise / 100:,.2f} ({requested_amount_paise} paise)  |  "
        f"Approval rule: pd_score < {PD_APPROVAL_THRESHOLD:.2f}"
    )

    results: dict[str, ScoringResult] = {}
    for filename in sample_files:
        csv_path = data_dir / filename
        txns = parse_csv_to_transactions(csv_path.read_bytes())
        cf_features = extract_cashflow_features(txns)
        decision = score_worker_cashflow(
            cf_features, requested_amount_paise=requested_amount_paise
        )
        results[filename] = decision

        verdict = "APPROVED" if decision.approved else "DECLINED"
        print(f"\n{'=' * 82}")
        print(f"Worker File      : {filename}")
        print(f"Decision         : {verdict}  (PD Score: {decision.pd_score:.4f} / {decision.pd_score:.2%})")
        print(
            f"Max Credit Limit : INR {decision.max_limit_paise / 100:,.2f} "
            f"({decision.max_limit_paise} paise)"
        )
        print(f"Mapped Features  : {decision.mapped_features}")
        print("Top 3 SHAP Feature Drivers:")
        for rank, driver in enumerate(decision.top_shap_drivers, start=1):
            print(f"  {rank}. [{driver.direction}] {driver.feature}: {driver.reason}")

    print(f"\n{'=' * 82}")
    return results


if __name__ == "__main__":
    evaluate_sample_csvs()
