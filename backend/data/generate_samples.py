"""Generate 4 realistic 90-day gig-worker UPI ledger CSVs and inspect their features.

Personas generated in `backend/data/samples/` (or `backend/data/`):
1. consistent_rider.csv  - Steady 6-day/wk delivery partner, disciplined obligations, zero bounces
2. volatile_driver.csv   - Lumpy intercity/surge cab payouts, dry spells, high income CV
3. high_bounce_risk.csv  - Over-leveraged worker with depleted EOD balances and NACH/AutoPay bounces
4. new_worker.csv        - 90-day statement where gig delivery payouts started ~21 days ago (thin file)
"""

from __future__ import annotations

import csv
import random
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

# Allow running directly via `python backend/data/generate_samples.py` from repo root or `backend/`
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.adapters.upi_parser import (  # noqa: E402
    CashFlowFeatures,
    extract_cashflow_features,
    parse_csv_to_transactions,
)

DATA_DIR = Path(__file__).resolve().parent
CSV_COLUMNS = [
    "txn_id",
    "timestamp",
    "direction",
    "amount_paise",
    "counterparty",
    "category",
    "status",
    "balance_after_paise",
    "narration",
]


@dataclass
class LedgerBuilder:
    """Stateful helper that maintains exact running integer-paise balances over 90 days."""

    prefix: str
    balance_paise: int
    rng: random.Random
    rows: list[dict[str, str | int]]

    def __init__(self, prefix: str, initial_balance_paise: int, seed: int) -> None:
        self.prefix = prefix
        self.balance_paise = initial_balance_paise
        self.rng = random.Random(seed)
        self.rows = []

    def _next_id(self, day: date) -> str:
        seq = len(self.rows) + 1
        return f"UPI-{self.prefix}-{day.strftime('%Y%m%d')}-{seq:04d}"

    def credit(
        self,
        day: date,
        hour: int,
        minute: int,
        amount_paise: int,
        counterparty: str,
        category: str,
        narration: str,
    ) -> None:
        ts = datetime.combine(day, time(hour, minute, self.rng.randint(0, 59)))
        self.balance_paise += amount_paise
        self.rows.append(
            {
                "txn_id": self._next_id(day),
                "timestamp": ts.isoformat(),
                "direction": "CREDIT",
                "amount_paise": amount_paise,
                "counterparty": counterparty,
                "category": category,
                "status": "SUCCESS",
                "balance_after_paise": self.balance_paise,
                "narration": narration,
            }
        )

    def debit_discretionary(
        self,
        day: date,
        hour: int,
        minute: int,
        desired_paise: int,
        min_floor_paise: int,
        counterparty: str,
        category: str,
        narration: str,
    ) -> bool:
        """Execute a discretionary UPI spend only if balance stays above min_floor_paise."""
        available = self.balance_paise - min_floor_paise
        if available < 20_00:  # Less than ₹20 headroom above floor
            return False
        actual_paise = min(desired_paise, available)
        # Round to whole rupees (100 paise) for realistic UPI spends
        actual_paise = (actual_paise // 100) * 100
        if actual_paise <= 0:
            return False

        ts = datetime.combine(day, time(hour, minute, self.rng.randint(0, 59)))
        self.balance_paise -= actual_paise
        self.rows.append(
            {
                "txn_id": self._next_id(day),
                "timestamp": ts.isoformat(),
                "direction": "DEBIT",
                "amount_paise": actual_paise,
                "counterparty": counterparty,
                "category": category,
                "status": "SUCCESS",
                "balance_after_paise": self.balance_paise,
                "narration": narration,
            }
        )
        return True

    def mandate_or_fixed_debit(
        self,
        day: date,
        hour: int,
        minute: int,
        amount_paise: int,
        counterparty: str,
        narration: str,
        allow_bounce: bool = True,
    ) -> bool:
        """Attempt a scheduled fixed obligation (rent/EMI/utility/NACH). Bounces if insufficient funds."""
        ts = datetime.combine(day, time(hour, minute, self.rng.randint(0, 59)))
        if self.balance_paise >= amount_paise:
            self.balance_paise -= amount_paise
            self.rows.append(
                {
                    "txn_id": self._next_id(day),
                    "timestamp": ts.isoformat(),
                    "direction": "DEBIT",
                    "amount_paise": amount_paise,
                    "counterparty": counterparty,
                    "category": "FIXED_OBLIGATION",
                    "status": "SUCCESS",
                    "balance_after_paise": self.balance_paise,
                    "narration": narration,
                }
            )
            return True

        if allow_bounce:
            self.rows.append(
                {
                    "txn_id": self._next_id(day),
                    "timestamp": ts.isoformat(),
                    "direction": "DEBIT",
                    "amount_paise": amount_paise,
                    "counterparty": counterparty,
                    "category": "BOUNCE",
                    "status": "BOUNCED",
                    "balance_after_paise": self.balance_paise,
                    "narration": f"{narration} - NACH/AUTOPAY RETURN INSUFFICIENT FUNDS",
                }
            )
        return False


def _build_consistent_rider(start_day: date) -> list[dict[str, str | int]]:
    """Swiggy/Zepto delivery partner: 6 days/week steady payouts, healthy cushion, 0 bounces."""
    ledger = LedgerBuilder(prefix="CR", initial_balance_paise=6800_00, seed=101)
    rng = ledger.rng

    for offset in range(90):
        day = start_day + timedelta(days=offset)

        # Fixed monthly obligations paid cleanly on schedule
        if day.day == 3:
            ledger.mandate_or_fixed_debit(
                day, 9, 15, 4500_00, "RAMESH HOUSE RENT", "UPI/RENTAL/MONTHLY ROOM RENT"
            )
        if day.day == 7:
            ledger.mandate_or_fixed_debit(
                day, 10, 5, 2250_00, "BAJAJ AUTO FINANCE", "NACH/EMI/SPLENDOR BIKE LOAN"
            )
        if day.day == 12:
            ledger.mandate_or_fixed_debit(
                day, 11, 20, 480_00, "BESCOM ELECTRICITY", "BBPS/BESCOM POWER BILL"
            )
        if day.day == 18:
            ledger.mandate_or_fixed_debit(
                day, 8, 45, 299_00, "JIO PREPAID AUTOPAY", "UPI AUTOPAY/JIO 28D PLAN"
            )

        # Works 6 days a week (takes Tuesdays off mostly, ~26 active days / 30d)
        is_workday = (day.weekday() != 1) or (rng.random() < 0.18)
        if is_workday:
            payout_rupees = rng.randint(960, 1280)
            platform = "SWIGGY INSTAMART PAYOUT" if offset % 2 == 0 else "ZEPTO RIDER SETTLEMENT"
            ledger.credit(
                day,
                8,
                rng.randint(10, 50),
                payout_rupees * 100,
                platform,
                "GIG_PAYOUT",
                f"NEFT/UPI DAILY PAYOUT {day.isoformat()}",
            )
            # Daily petrol refill on workdays
            fuel_rupees = rng.randint(170, 230)
            ledger.debit_discretionary(
                day,
                13,
                rng.randint(5, 55),
                fuel_rupees * 100,
                4200_00,
                "HPCL PETROL BUNK",
                "FUEL",
                "UPI/FUEL/2W PETROL",
            )

        # Daily meals & groceries
        food_rupees = rng.randint(190, 340)
        ledger.debit_discretionary(
            day,
            20,
            rng.randint(0, 55),
            food_rupees * 100,
            4200_00,
            "ANNAPOORNA KIRANA & TIFFIN",
            "LIVING_EXPENSE",
            "UPI/GROCERY AND MEALS",
        )

        # Occasional weekend family remittance
        if day.weekday() == 6 and offset % 14 == 0:
            ledger.debit_discretionary(
                day,
                18,
                30,
                1800_00,
                4500_00,
                "SUNITA DEVI FAMILY",
                "PEER_TRANSFER",
                "UPI/FAMILY SUPPORT",
            )

    return ledger.rows


def _build_volatile_driver(start_day: date) -> list[dict[str, str | int]]:
    """Uber/Outstation cab driver: 12-15 big earning days/month, dry gaps, high CV, 0 bounces."""
    ledger = LedgerBuilder(prefix="VD", initial_balance_paise=4200_00, seed=202)
    rng = ledger.rng

    for offset in range(90):
        day = start_day + timedelta(days=offset)

        # Higher fixed vehicle & rent commitments, timed safely with buffer
        if day.day == 5:
            ledger.mandate_or_fixed_debit(
                day, 9, 30, 5200_00, "LAKSHMI NIVAS RENT", "UPI/MONTHLY FLAT SHARE RENT"
            )
        if day.day == 10:
            ledger.mandate_or_fixed_debit(
                day, 10, 15, 4600_00, "MAHINDRA FINANCE EMI", "NACH/CAB VEHICLE EMI"
            )
        if day.day == 20:
            ledger.mandate_or_fixed_debit(
                day, 9, 0, 349_00, "AIRTEL AUTOPAY", "UPI AUTOPAY/AIRTEL DATA PACK"
            )

        # Clustered/lumpy trips: ~43% of days active, with occasional outstation spikes
        worked_today = rng.random() < 0.44
        # Ensure cash cushion right before the 4th/9th for rent/EMI so volatile != high-bounce
        if day.day in {2, 3, 4, 8, 9}:
            worked_today = True

        if worked_today:
            if rng.random() < 0.28:
                # Airport / outstation surge day
                payout_rupees = rng.randint(2900, 4800)
                narration = "UBER OUTSTATION & SURGE SETTLEMENT"
            else:
                payout_rupees = rng.randint(1350, 2350)
                narration = "OLA / UBER FLEET PAYOUT"

            ledger.credit(
                day,
                11,
                rng.randint(0, 55),
                payout_rupees * 100,
                "UBER INDIA SYSTEMS PVT LTD",
                "GIG_PAYOUT",
                narration,
            )
            cng_rupees = rng.randint(480, 820)
            ledger.debit_discretionary(
                day,
                16,
                rng.randint(0, 55),
                cng_rupees * 100,
                850_00,
                "GAIL CNG STATION",
                "FUEL",
                "UPI/CNG REFILL",
            )

        living_rupees = rng.randint(360, 680)
        ledger.debit_discretionary(
            day,
            21,
            rng.randint(0, 50),
            living_rupees * 100,
            1450_00,
            "SRI SAI DARSHINI & MART",
            "LIVING_EXPENSE",
            "UPI/FOOD & DAILY NEEDS",
        )

    return ledger.rows


def _build_high_bounce_risk(start_day: date) -> list[dict[str, str | int]]:
    """Over-leveraged rider: stacked app loans (~60% fixed outflow), thin EOD balance, NACH bounces."""
    ledger = LedgerBuilder(prefix="HB", initial_balance_paise=2400_00, seed=303)
    rng = ledger.rng
    pending_retries: list[tuple[date, int, str, str]] = []

    for offset in range(90):
        day = start_day + timedelta(days=offset)

        # Scheduled fixed obligations hit in the morning BEFORE midday gig payout settles
        if day.day == 3:
            if not ledger.mandate_or_fixed_debit(
                day, 8, 30, 4800_00, "HOUSE OWNER RENT", "UPI AUTOPAY/MONTHLY RENT"
            ):
                pending_retries.append((day + timedelta(days=3), 4800_00, "HOUSE OWNER RENT", "UPI/RENT RETRY SETTLEMENT"))
        if day.day == 7:
            if not ledger.mandate_or_fixed_debit(
                day, 9, 0, 3600_00, "HERO FINCORP BIKE EMI", "NACH/2W LOAN EMI"
            ):
                pending_retries.append((day + timedelta(days=4), 3600_00, "HERO FINCORP BIKE EMI", "NACH/2W LOAN EMI REPRESENTMENT"))
        if day.day == 14:
            if not ledger.mandate_or_fixed_debit(
                day, 9, 15, 2500_00, "KREDITBEE PERSONAL LOAN", "NACH/APP LOAN EMI"
            ):
                pending_retries.append((day + timedelta(days=3), 2500_00, "KREDITBEE PERSONAL LOAN", "NACH/APP LOAN REPRESENTMENT"))
        if day.day == 22:
            if not ledger.mandate_or_fixed_debit(
                day, 9, 45, 1950_00, "NAVI FINTECH LOAN", "UPI AUTOPAY/MICRO PERSONAL LOAN"
            ):
                pending_retries.append((day + timedelta(days=3), 1950_00, "NAVI FINTECH LOAN", "UPI AUTOPAY/LOAN RETRY"))
        if day.day == 26:
            ledger.mandate_or_fixed_debit(
                day, 8, 20, 349_00, "VI PREPAID AUTOPAY", "UPI AUTOPAY/MOBILE PLAN"
            )

        # Irregular payouts (~55% of days), arriving afternoon
        if rng.random() < 0.56:
            payout_rupees = rng.randint(980, 1480)
            ledger.credit(
                day,
                14,
                rng.randint(0, 50),
                payout_rupees * 100,
                "ZOMATO DELIVERY PAYOUT",
                "GIG_PAYOUT",
                "UPI/ZOMATO PARTNER SETTLEMENT",
            )

        # Execute NACH re-presentments in the late afternoon after payouts
        remaining_retries: list[tuple[date, int, str, str]] = []
        for retry_day, amt, party, narr in pending_retries:
            if day == retry_day:
                ledger.mandate_or_fixed_debit(day, 16, 30, amt, party, narr, allow_bounce=False)
            elif day < retry_day:
                remaining_retries.append((retry_day, amt, party, narr))
        pending_retries = remaining_retries

        # Discretionary spend drains excess cash, leaving EOD cushion very low (~₹75) before key mandate dates
        floor_paise = 75_00 if day.day in {2, 6, 13, 21} else 1600_00
        spend_rupees = rng.randint(260, 540) if floor_paise == 1600_00 else rng.randint(900, 2200)
        ledger.debit_discretionary(
            day,
            20,
            rng.randint(10, 55),
            spend_rupees * 100,
            floor_paise,
            "LOCAL PETROL & DHABA",
            "LIVING_EXPENSE",
            "UPI/DAILY FUEL & CASH OUTFLOW",
        )

    return ledger.rows


def _build_new_worker(start_day: date) -> list[dict[str, str | int]]:
    """Thin-file worker: 90-day bank statement, onboarded to gig work only in the last 21 days."""
    ledger = LedgerBuilder(prefix="NW", initial_balance_paise=1650_00, seed=404)
    rng = ledger.rng

    for offset in range(90):
        day = start_day + timedelta(days=offset)

        # Small monthly mobile recharge across all 3 months + modest hostel/PG rent in month 3
        if day.day == 15:
            ledger.mandate_or_fixed_debit(
                day, 9, 10, 239_00, "JIO PREPAID RECHARGE", "UPI/JIO MONTHLY RECHARGE"
            )

        if offset < 75:
            # Pre-gig period (first 75 days): occasional small family transfer & modest student/job-seeker spends
            if offset in {4, 34, 56}:
                ledger.credit(
                    day,
                    14,
                    20,
                    1500_00,
                    "RAJESH KUMAR FATHER",
                    "PEER_TRANSFER",
                    "UPI/POCKET & JOB SEARCH SUPPORT",
                )
            if offset % 5 == 0:
                snack_rupees = rng.randint(60, 130)
                ledger.debit_discretionary(
                    day,
                    19,
                    15,
                    snack_rupees * 100,
                    950_00,
                    "GANESH TEA & MESS",
                    "LIVING_EXPENSE",
                    "UPI/MESS MEAL",
                )
        else:
            # Last 15 days: newly onboarded Swiggy EV delivery rider (~12 active days in trailing 30d)
            if offset == 77:
                ledger.mandate_or_fixed_debit(
                    day, 10, 0, 2200_00, "SAI PG HOSTEL RENT", "UPI/PG ACCOMMODATION RENT"
                )

            if day.weekday() != 3:  # ~12-13 active days over 15-day gig tenure
                payout_rupees = rng.randint(820, 1080)
                ledger.credit(
                    day,
                    8,
                    rng.randint(15, 50),
                    payout_rupees * 100,
                    "SWIGGY DELIVERY PAYOUT",
                    "GIG_PAYOUT",
                    "UPI/NEW PARTNER PAYOUT",
                )
                # EV battery swap + meals
                ledger.debit_discretionary(
                    day,
                    17,
                    30,
                    rng.randint(160, 240) * 100,
                    900_00,
                    "SUN MOBILITY EV SWAP",
                    "FUEL",
                    "UPI/EV BATTERY SWAP",
                )

            ledger.debit_discretionary(
                day,
                20,
                40,
                rng.randint(140, 250) * 100,
                900_00,
                "UDUPI TIFFIN CENTER",
                "LIVING_EXPENSE",
                "UPI/DINNER & GROCERIES",
            )

    return ledger.rows


def write_csv(path: Path, rows: list[dict[str, str | int]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def format_paise_as_inr(paise: int) -> str:
    return f"INR {paise / 100:,.2f} ({paise} paise)"


def print_feature_report(filename: str, txn_count: int, features: CashFlowFeatures) -> None:
    print(f"\n{'=' * 74}")
    print(f"Dataset: {filename}  |  Transactions: {txn_count}")
    print(f"{'-' * 74}")
    print(f"  avg_monthly_inflow_paise : {features.avg_monthly_inflow_paise:>10d}  ({format_paise_as_inr(features.avg_monthly_inflow_paise)})")
    print(f"  avg_daily_inflow_paise   : {features.avg_daily_inflow_paise:>10d}  ({format_paise_as_inr(features.avg_daily_inflow_paise)})")
    print(f"  active_earning_days_30d  : {features.active_earning_days_30d:>10d}  days")
    print(f"  income_cv                : {features.income_cv:>10.4f}")
    print(f"  fixed_outflow_ratio      : {features.fixed_outflow_ratio:>10.4f}")
    print(f"  min_eod_balance_paise    : {features.min_eod_balance_paise:>10d}  ({format_paise_as_inr(features.min_eod_balance_paise)})")
    print(f"  bounce_count_90d         : {features.bounce_count_90d:>10d}")


def generate_all_samples(output_dir: Path = DATA_DIR) -> dict[str, CashFlowFeatures]:
    """Generate the 4 sample 90-day gig-worker CSVs and return their extracted features."""
    end_day = date(2026, 12, 9)
    start_day = end_day - timedelta(days=89)  # Exact 90-day inclusive window

    builders = {
        "consistent_rider.csv": _build_consistent_rider,
        "volatile_driver.csv": _build_volatile_driver,
        "high_bounce_risk.csv": _build_high_bounce_risk,
        "new_worker.csv": _build_new_worker,
    }

    results: dict[str, CashFlowFeatures] = {}
    print(f"Generating 90-day UPI sample ledgers ({start_day.isoformat()} to {end_day.isoformat()})...")

    for filename, builder_fn in builders.items():
        csv_path = output_dir / filename
        rows = builder_fn(start_day)
        write_csv(csv_path, rows)

        csv_bytes = csv_path.read_bytes()
        txns = parse_csv_to_transactions(csv_bytes)
        features = extract_cashflow_features(txns)
        results[filename] = features
        print_feature_report(filename, len(txns), features)

    print(f"\n{'=' * 74}")
    print(f"Saved 4 CSV files to: {output_dir}")
    return results


if __name__ == "__main__":
    generate_all_samples()
