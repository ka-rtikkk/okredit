"""Phase 4 & 5 FastAPI endpoint, TreeSHAP explanation, and multi-thread concurrency tests."""

from __future__ import annotations

import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from app.db.init_db import init_db
from app.main import app

DATA_DIR = Path(__file__).resolve().parents[1] / "data"


def test_health_and_samples_endpoints() -> None:
    init_db()
    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        h_data = health.json()
        assert h_data["status"] == "ok"
        assert h_data["model_loaded"] is True
        assert h_data["database_ok"] is True

        samples = client.get("/samples")
        assert samples.status_code == 200
        s_data = samples.json()
        assert len(s_data) == 4
        names = {item["sample_name"] for item in s_data}
        assert names == {
            "consistent_rider",
            "volatile_driver",
            "high_bounce_risk",
            "new_worker",
        }

        csv_dl = client.get("/samples/new_worker/csv")
        assert csv_dl.status_code == 200
        assert "text/csv" in csv_dl.headers.get("content-type", "")
        assert 'attachment; filename="new_worker.csv"' in csv_dl.headers.get(
            "content-disposition", ""
        )
        assert "txn_id,timestamp,direction,amount_paise" in csv_dl.text


def test_underwrite_sample_persona_csv_upload_and_json_transactions() -> None:
    with TestClient(app) as client:
        # 1. Sample persona underwriting (consistent_rider -> APPROVED)
        resp_sample = client.post(
            "/underwrite",
            json={
                "sample_name": "consistent_rider",
                "requested_amount_paise": 3500_00,
                "tenure_days": 90,
            },
        )
        assert resp_sample.status_code == 200
        data_sample = resp_sample.json()
        assert data_sample["approved"] is True
        assert data_sample["pd_score"] < 0.18
        assert data_sample["daily_installment_paise"] > 0
        assert len(data_sample["shap_drivers"]) == 3
        explanation = data_sample["explanation"]
        assert "INR 3,500" in explanation
        assert "approved" in explanation.lower()
        # Verify 2-3 clear sentences (avoid splitting on decimal points like 1.97%)
        sentences = [s.strip() for s in re.split(r"\.(?:\s+|$)", explanation.strip()) if s.strip()]
        assert 2 <= len(sentences) <= 3

        # 2. Multipart CSV upload underwriting (high_bounce_risk.csv -> DECLINED)
        csv_bytes = (DATA_DIR / "high_bounce_risk.csv").read_bytes()
        resp_csv = client.post(
            "/underwrite",
            data={"requested_amount_paise": "350000", "tenure_days": "60"},
            files={"file": ("high_bounce_risk.csv", csv_bytes, "text/csv")},
        )
        assert resp_csv.status_code == 200
        data_csv = resp_csv.json()
        assert data_csv["approved"] is False
        assert data_csv["max_limit_paise"] == 0
        assert "INR 0" in data_csv["explanation"]

        # 3. Raw JSON `transactions` payload underwriting
        base_ts = datetime(2026, 10, 1, 9, 0, 0)
        running_balance = 6000_00
        json_txns = []
        for day_idx in range(60):
            ts = base_ts + timedelta(days=day_idx)
            running_balance += 1100_00
            json_txns.append(
                {
                    "txn_id": f"J-CR-{day_idx}",
                    "timestamp": ts.isoformat(),
                    "direction": "CREDIT",
                    "amount_paise": 1100_00,
                    "counterparty": "SWIGGY PAYOUT",
                    "category": "GIG_PAYOUT",
                    "status": "SUCCESS",
                    "balance_after_paise": running_balance,
                }
            )
            running_balance -= 350_00
            json_txns.append(
                {
                    "txn_id": f"J-DR-{day_idx}",
                    "timestamp": (ts + timedelta(hours=8)).isoformat(),
                    "direction": "DEBIT",
                    "amount_paise": 350_00,
                    "counterparty": "HPCL FUEL & FOOD",
                    "category": "LIVING_EXPENSE",
                    "status": "SUCCESS",
                    "balance_after_paise": running_balance,
                }
            )

        resp_json = client.post(
            "/underwrite",
            json={
                "transactions": json_txns,
                "requested_amount_paise": 4000_00,
                "tenure_days": 120,
            },
        )
        assert resp_json.status_code == 200
        data_json = resp_json.json()
        assert data_json["approved"] is True
        assert data_json["tenure_days"] == 120
        assert "INR 4,000" in data_json["explanation"]
        assert len(data_json["shap_drivers"]) == 3


def test_concurrent_collect_idempotency_and_ledger_audit() -> None:
    init_db()
    borrower_id = f"concurrent-rider-{uuid.uuid4().hex[:10]}"

    with TestClient(app) as client:
        disb_resp = client.post(
            "/loans/disburse",
            json={
                "borrower_id": borrower_id,
                "principal_paise": 6000_00,
                "tenure_days": 60,
                "pd_score": 0.0250,
                "shap_reasons": [{"feature": "MonthlyIncome", "shap_value": -0.18}],
            },
        )
        assert disb_resp.status_code == 200
        disb_data = disb_resp.json()
        loan_id = disb_data["loan_id"]
        assert disb_data["status"] == "ACTIVE"
        assert len(disb_data["repayment_schedule"]) == 60

    shared_idempotency_key = f"idem-concurrent-5x-{uuid.uuid4().hex}"

    def _fire_collect(_worker_idx: int) -> tuple[int, dict]:
        with TestClient(app) as thread_client:
            resp = thread_client.post(
                f"/loans/{loan_id}/collect",
                json={
                    "idempotency_key": shared_idempotency_key,
                    "simulate_failure": False,
                },
            )
            return resp.status_code, resp.json()

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(_fire_collect, range(5)))

    # 1. All 5 concurrent requests must succeed cleanly with HTTP 200 (zero 500 errors)
    status_codes = [code for code, _ in results]
    assert status_codes == [200, 200, 200, 200, 200]

    payloads = [body for _, body in results]
    outcomes = [p["receipt"]["outcome"] for p in payloads]
    assert outcomes.count("PAID") == 1
    assert outcomes.count("DUPLICATE") == 4

    # Every response references Day 1 and the exact same ledger transaction_group_id
    txn_groups = {p["receipt"]["transaction_group_id"] for p in payloads}
    assert len(txn_groups) == 1
    only_collect_txn_group = next(iter(txn_groups))
    assert only_collect_txn_group is not None
    assert all(p["receipt"]["day_number"] == 1 for p in payloads)

    # 2. Verify via GET /loans/{loan_id} that ONLY 1 collection debit was posted
    with TestClient(app) as client:
        loan_detail_resp = client.get(f"/loans/{loan_id}")
        assert loan_detail_resp.status_code == 200
        detail = loan_detail_resp.json()

        paid_days = [r for r in detail["repayment_schedule"] if r["status"] == "PAID"]
        assert len(paid_days) == 1
        assert paid_days[0]["day_number"] == 1

        # Ledger entries for this borrower:
        # 1 disbursement DEBIT (on BORROWER) + 1 disbursement CREDIT (on LENDER_POOL)
        # + 1 collection DEBIT (on LENDER_POOL) + collection CREDITs (BORROWER + INTEREST_INCOME)
        entries = detail["ledger_entries"]
        collection_debits = [
            e
            for e in entries
            if e["entry_type"] == "DEBIT" and e["idempotency_key"] == shared_idempotency_key
        ]
        assert len(collection_debits) == 1
        assert collection_debits[0]["transaction_group_id"] == only_collect_txn_group

        # 3. Verify GET /ledger/audit confirms global & per-group zero-sum balance
        audit_resp = client.get("/ledger/audit")
        assert audit_resp.status_code == 200
        audit_data = audit_resp.json()
        assert audit_data["is_balanced"] is True
        assert audit_data["total_debit_paise"] == audit_data["total_credit_paise"]
        assert audit_data["imbalanced_groups"] == []
