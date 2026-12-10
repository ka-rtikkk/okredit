"""Train and calibrate Okredit's LightGBM credit underwriting model on Give Me Some Credit.

Features (mapped from 90-day UPI cash-flow features at inference time):
1. RevolvingUtilizationOfUnsecuredLines
2. DebtRatio
3. MonthlyIncome
4. NumberOfTime30-59DaysPastDueNotWorse
5. NumberOfTimes90DaysLate

Target:
- SeriousDlqin2yrs (binary 0/1 default indicator)
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from lightgbm import LGBMClassifier
from sklearn.calibration import CalibratedClassifierCV
from sklearn.frozen import FrozenEstimator
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from sklearn.model_selection import train_test_split

ML_DIR = Path(__file__).resolve().parent
BACKEND_DIR = ML_DIR.parent
DEFAULT_DATA_PATH = BACKEND_DIR / "data" / "cs-training.csv"
DEFAULT_MODEL_PATH = ML_DIR / "model.joblib"

TARGET_COLUMN = "SeriousDlqin2yrs"
FEATURE_COLUMNS: list[str] = [
    "RevolvingUtilizationOfUnsecuredLines",
    "DebtRatio",
    "MonthlyIncome",
    "NumberOfTime30-59DaysPastDueNotWorse",
    "NumberOfTimes90DaysLate",
]

DELINQUENCY_COLUMNS: tuple[str, ...] = (
    "NumberOfTime30-59DaysPastDueNotWorse",
    "NumberOfTimes90DaysLate",
)


def fit_cleaning_stats(df_train: pd.DataFrame) -> dict[str, Any]:
    """Compute leak-free imputation medians and clipping bounds solely from training rows."""
    work = df_train[FEATURE_COLUMNS].copy()
    for col in DELINQUENCY_COLUMNS:
        work.loc[work[col] >= 96, col] = np.nan

    income_median = float(work["MonthlyIncome"].median())
    # In Give Me Some Credit, rows with missing MonthlyIncome store raw dollar debt in DebtRatio
    missing_inc_high_dr = work["MonthlyIncome"].isna() & (work["DebtRatio"] > 10.0)
    work.loc[missing_inc_high_dr, "DebtRatio"] = (
        work.loc[missing_inc_high_dr, "DebtRatio"] / max(income_median, 1.0)
    )

    medians = {col: float(work[col].median()) for col in FEATURE_COLUMNS}
    return {
        "medians": medians,
        "revolving_cap": 10.0,
        "debt_ratio_cap": 10.0,
        "delinquency_sentinel": 96,
    }


def clean_features(df: pd.DataFrame, stats: dict[str, Any]) -> pd.DataFrame:
    """Apply consistent missing-value handling and sentinel cleaning to a feature DataFrame."""
    work = df[FEATURE_COLUMNS].astype(float).copy()
    medians: dict[str, float] = stats["medians"]
    sentinel: int = stats.get("delinquency_sentinel", 96)

    for col in DELINQUENCY_COLUMNS:
        work.loc[work[col] >= sentinel, col] = np.nan

    income_median = max(medians["MonthlyIncome"], 1.0)
    missing_inc_high_dr = (work["MonthlyIncome"].isna() | (work["MonthlyIncome"] <= 0)) & (
        work["DebtRatio"] > 10.0
    )
    work.loc[missing_inc_high_dr, "DebtRatio"] = (
        work.loc[missing_inc_high_dr, "DebtRatio"] / income_median
    )

    work["RevolvingUtilizationOfUnsecuredLines"] = work[
        "RevolvingUtilizationOfUnsecuredLines"
    ].clip(lower=0.0, upper=float(stats.get("revolving_cap", 10.0)))
    work["DebtRatio"] = work["DebtRatio"].clip(
        lower=0.0, upper=float(stats.get("debt_ratio_cap", 10.0))
    )
    work["MonthlyIncome"] = work["MonthlyIncome"].clip(lower=0.0)

    for col in FEATURE_COLUMNS:
        work[col] = work[col].fillna(medians[col])

    return work


def train_and_save_model(
    data_path: Path = DEFAULT_DATA_PATH,
    model_path: Path = DEFAULT_MODEL_PATH,
    random_state: int = 42,
) -> dict[str, Any]:
    """Train balanced LightGBM + isotonic probability calibration and persist artifact."""
    if not data_path.exists():
        raise FileNotFoundError(f"Training dataset not found at {data_path}")

    print(f"Loading training dataset from: {data_path}")
    raw_df = pd.read_csv(data_path)
    missing_cols = [c for c in [TARGET_COLUMN, *FEATURE_COLUMNS] if c not in raw_df.columns]
    if missing_cols:
        raise ValueError(f"Dataset missing required columns: {missing_cols}")

    raw_df = raw_df.dropna(subset=[TARGET_COLUMN]).copy()
    y_all = raw_df[TARGET_COLUMN].astype(int)
    X_all_raw = raw_df[FEATURE_COLUMNS]

    print(
        f"Total rows: {len(raw_df):,}  |  Base default rate: {y_all.mean():.4%}  |  "
        f"Missing MonthlyIncome: {int(X_all_raw['MonthlyIncome'].isna().sum()):,}"
    )

    # 80/20 stratified train/validation split
    X_train_raw, X_val_raw, y_train, y_val = train_test_split(
        X_all_raw,
        y_all,
        test_size=0.20,
        stratify=y_all,
        random_state=random_state,
    )

    # Fit imputation/cleaning stats strictly on training split
    cleaning_stats = fit_cleaning_stats(X_train_raw)
    X_train = clean_features(X_train_raw, cleaning_stats)
    X_val = clean_features(X_val_raw, cleaning_stats)

    # Carve out a 15% stratified calibration fold from the 80% training split
    # so FrozenEstimator(base_lgbm) is calibrated cleanly without touching X_val
    X_fit, X_cal, y_fit, y_cal = train_test_split(
        X_train,
        y_train,
        test_size=0.15,
        stratify=y_train,
        random_state=random_state,
    )

    # Monotone constraints enforce sound credit underwriting directionality:
    # +1 RevolvingUtilization, +1 DebtRatio, -1 MonthlyIncome, +1 30-59DPD, +1 90DPD
    base_lgbm = LGBMClassifier(
        n_estimators=350,
        learning_rate=0.035,
        num_leaves=31,
        max_depth=6,
        min_child_samples=80,
        subsample=0.85,
        colsample_bytree=0.90,
        reg_alpha=1.0,
        reg_lambda=2.0,
        monotone_constraints=[1, 1, -1, 1, 1],
        class_weight="balanced",
        random_state=random_state,
        n_jobs=1,
        verbose=-1,
    )
    base_lgbm.fit(X_fit, y_fit)

    calibrated_model = CalibratedClassifierCV(
        estimator=FrozenEstimator(base_lgbm),
        method="sigmoid",
    )
    calibrated_model.fit(X_cal, y_cal)

    val_probs = calibrated_model.predict_proba(X_val)[:, 1]
    roc_auc = float(roc_auc_score(y_val, val_probs))
    pr_auc = float(average_precision_score(y_val, val_probs))
    brier = float(brier_score_loss(y_val, val_probs))

    print("\nValidation Metrics (20% Stratified Holdout = 30,000 borrowers):")
    print(f"  ROC-AUC          : {roc_auc:.4f}")
    print(f"  PR-AUC           : {pr_auc:.4f}")
    print(f"  Brier Score      : {brier:.4f}")
    print(
        f"  Mean Predicted PD: {float(val_probs.mean()):.4%} "
        f"(Actual Val Default Rate: {float(y_val.mean()):.4%})"
    )

    artifact: dict[str, Any] = {
        "model": calibrated_model,
        "base_estimator": base_lgbm,
        "features": FEATURE_COLUMNS,
        "cleaning_stats": cleaning_stats,
        "pd_approval_threshold": 0.18,
        "metrics": {
            "roc_auc": round(roc_auc, 6),
            "pr_auc": round(pr_auc, 6),
            "brier_score": round(brier, 6),
            "val_default_rate": round(float(y_val.mean()), 6),
            "val_mean_predicted_pd": round(float(val_probs.mean()), 6),
        },
    }

    model_path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(artifact, model_path)
    print(f"\nSaved calibrated model + feature list to: {model_path}")
    return artifact


if __name__ == "__main__":
    train_and_save_model()
