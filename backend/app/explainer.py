"""Deterministic plain-English borrower explanation generator backed by TreeSHAP drivers.

Translates LightGBM calibrated `pd_score`, `approved` decision, `max_limit_paise`,
90-day UPI `CashFlowFeatures`, and the top 3 TreeSHAP drivers into 2-3 clear,
empathetic sentences without ever inventing numbers or contradicting the model.
"""

from __future__ import annotations

from app.adapters.upi_parser import CashFlowFeatures
from ml.scorer import PD_APPROVAL_THRESHOLD, SHAPDriver, ScoringResult


def _format_inr(paise: int) -> str:
    """Format integer paise into a human-friendly INR string without rounding loss."""
    if paise % 100 == 0:
        return f"INR {paise // 100:,}"
    return f"INR {paise / 100:,.2f}"


def _describe_driver(
    driver: SHAPDriver,
    features: CashFlowFeatures,
    requested_amount_paise: int,
) -> str:
    """Convert a single SHAPDriver into an accurate plain-English clause using real metrics."""
    helped = driver.shap_value < 0.0
    name = driver.feature
    bounces = features.bounce_count_90d
    bounce_word = "bounce" if bounces == 1 else "bounces"

    if name == "RevolvingUtilizationOfUnsecuredLines":
        if helped:
            return (
                f"a healthy minimum end-of-day balance of {_format_inr(features.min_eod_balance_paise)} "
                f"comfortably covering a {_format_inr(requested_amount_paise)} advance"
            )
        if features.min_eod_balance_paise < 500_00:
            return (
                f"a low minimum end-of-day balance of {_format_inr(features.min_eod_balance_paise)} "
                f"leaving a tight buffer for {_format_inr(requested_amount_paise)}"
            )
        return (
            f"requesting {_format_inr(requested_amount_paise)} against your current cash buffer "
            f"(minimum end-of-day balance {_format_inr(features.min_eod_balance_paise)})"
        )

    if name == "DebtRatio":
        if helped:
            return (
                f"manageable fixed commitments at {features.fixed_outflow_ratio:.1%} of your inflows "
                f"({driver.feature_value:.1%} including this advance)"
            )
        return (
            f"fixed obligations plus repayments reaching {driver.feature_value:.1%} of your monthly inflows "
            f"(existing fixed outflows {features.fixed_outflow_ratio:.1%})"
        )

    if name == "MonthlyIncome":
        if helped:
            return (
                f"steady monthly inflows averaging {_format_inr(features.avg_monthly_inflow_paise)} across "
                f"{features.active_earning_days_30d} active earning days in the last 30 days"
            )
        return (
            f"a 90-day average monthly inflow of {_format_inr(features.avg_monthly_inflow_paise)} across "
            f"{features.active_earning_days_30d} recent active earning days (income volatility CV {features.income_cv:.2f})"
        )

    if name == "NumberOfTime30-59DaysPastDueNotWorse":
        if helped:
            return f"a clean 90-day record with {bounces} UPI or mandate {bounce_word}"
        return f"{bounces} recent UPI or auto-debit {bounce_word} in the last 90 days"

    if name == "NumberOfTimes90DaysLate":
        if helped:
            return f"zero repeated mandate defaults ({bounces} total {bounce_word} in 90 days)"
        return f"repeated payment reversals ({bounces} bounced debits over the last 90 days)"

    return f"{driver.cashflow_signal.lower()} ({driver.feature_value:.2f})"


def _join_clauses(clauses: list[str]) -> str:
    if not clauses:
        return ""
    if len(clauses) == 1:
        return clauses[0]
    if len(clauses) == 2:
        return f"{clauses[0]} and {clauses[1]}"
    return f"{', '.join(clauses[:-1])}, and {clauses[-1]}"


def _build_drivers_sentence(
    drivers: list[SHAPDriver],
    features: CashFlowFeatures,
    requested_amount_paise: int,
    approved: bool,
) -> str:
    risk_reducing = [
        _describe_driver(d, features, requested_amount_paise)
        for d in drivers
        if d.shap_value < 0.0
    ]
    risk_increasing = [
        _describe_driver(d, features, requested_amount_paise)
        for d in drivers
        if d.shap_value >= 0.0
    ]

    if approved:
        if risk_reducing and risk_increasing:
            return (
                f"Your decision was supported by {_join_clauses(risk_reducing)}, "
                f"which outweighed {_join_clauses(risk_increasing)}."
            )
        if risk_reducing:
            return f"Your approval was driven by {_join_clauses(risk_reducing)}."
        return (
            f"Although the model noted {_join_clauses(risk_increasing)}, "
            f"your overall cash-flow risk stayed safely within our approval limit."
        )

    if risk_increasing and risk_reducing:
        return (
            f"The primary factors raising risk were {_join_clauses(risk_increasing)}, "
            f"even though {_join_clauses(risk_reducing)} worked in your favor."
        )
    if risk_increasing:
        return f"The key factors behind this assessment were {_join_clauses(risk_increasing)}."
    return f"Your profile reflected {_join_clauses(risk_reducing)}."


def generate_borrower_explanation(
    features: CashFlowFeatures,
    score_result: ScoringResult,
    requested_amount_paise: int,
) -> str:
    """Deterministically generate a 2-3 sentence empathetic plain-English underwriting summary."""
    req_str = _format_inr(requested_amount_paise)
    limit_str = _format_inr(score_result.max_limit_paise)
    pd_pct = f"{score_result.pd_score * 100:.2f}%"
    thresh_pct = f"{PD_APPROVAL_THRESHOLD * 100:.1f}%"

    top_drivers = list(score_result.top_shap_drivers[:3])
    sentence_2 = _build_drivers_sentence(
        top_drivers,
        features,
        requested_amount_paise,
        score_result.approved,
    )

    if score_result.approved:
        sentence_1 = (
            f"Good news: your micro-advance request for {req_str} is approved with an estimated "
            f"default risk of {pd_pct} (below our {thresh_pct} ceiling) and an eligible limit up to {limit_str}."
        )
        sentence_3 = (
            "Repayments are split into small daily installments aligned with your payout cycle "
            "so your day-to-day cash buffer stays comfortable."
        )
        return f"{sentence_1} {sentence_2} {sentence_3}"

    if score_result.max_limit_paise > 0:
        sentence_1 = (
            f"We couldn't approve the full {req_str} request right now because the estimated "
            f"default risk of {pd_pct} is above our {thresh_pct} safety threshold, but you do "
            f"qualify for a starter advance of up to {limit_str}."
        )
        sentence_3 = (
            f"Choosing an amount at or below {limit_str}—or building a few more weeks of steady "
            "earning days—can help you unlock a higher limit soon."
        )
        return f"{sentence_1} {sentence_2} {sentence_3}"

    sentence_1 = (
        f"We aren't able to approve your {req_str} request today because the estimated default "
        f"risk of {pd_pct} is above our {thresh_pct} safety threshold (current eligible limit: INR 0)."
    )
    sentence_3 = (
        "Maintaining a healthier end-of-day balance cushion and avoiding auto-debit bounces over "
        "your upcoming payout cycles will help strengthen your eligibility."
    )
    return f"{sentence_1} {sentence_2} {sentence_3}"
