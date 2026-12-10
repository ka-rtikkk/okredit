"""FastAPI HTTP interface for Okredit: Cash-Flow Underwriting & Double-Entry Micro-Ledger."""

from __future__ import annotations

import json
import os
import sys
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

APP_DIR = Path(__file__).resolve().parent
BACKEND_DIR = APP_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

ENV_PATH = BACKEND_DIR / ".env"
load_dotenv(ENV_PATH, override=False)

from app.adapters.upi_parser import (  # noqa: E402
    CashFlowFeatures,
    UPITransaction,
    extract_cashflow_features,
    parse_csv_to_transactions,
)
from app.db.init_db import get_connection  # noqa: E402
from app.explainer import generate_borrower_explanation  # noqa: E402
from app.ledger import (  # noqa: E402
    CollectionReceipt,
    LedgerAuditResult,
     audit_ledger,
    calculate_daily_installment_paise,
    collect_daily_installment,
    disburse_loan,
)
from ml.scorer import (  # noqa: E402
    DEFAULT_MODEL_PATH,
    SHAPDriver,
    _load_bundle,
    score_worker_cashflow,
)

DATA_DIR = BACKEND_DIR / "data"
DEFAULT_APR_BPS: int = 2400

SAMPLE_PERSONAS: dict[str, dict[str, str]] = {
    "consistent_rider": {
        "filename": "consistent_rider.csv",
        "title": "Consistent Delivery Rider",
        "description": "Steady 6-day/week Swiggy/Zepto delivery partner with healthy EOD reserves and zero bounces.",
    },
    "volatile_driver": {
        "filename": "volatile_driver.csv",
        "title": "Volatile Cab Driver",
        "description": "Uber/outstation driver with lumpy surge earnings, multi-day idle gaps, and thinner cash cushions.",
    },
    "high_bounce_risk": {
        "filename": "high_bounce_risk.csv",
        "title": "High Bounce Risk Worker",
        "description": "Over-leveraged rider with stacked loan mandates, near-zero EOD balances, and repeated NACH bounces.",
    },
    "new_worker": {
        "filename": "new_worker.csv",
        "title": "Newly Onboarded Gig Worker",
        "description": "Thin-file rider who started gig payouts ~15 days ago within a 90-day bank statement window.",
    },
}

allowed_origins: list[str] = ["http://localhost:3000"]
frontend_url = os.getenv("FRONTEND_URL", "").strip()
if frontend_url and frontend_url not in allowed_origins:
    allowed_origins.append(frontend_url)

app = FastAPI(
    title="Okredit API",
    description="Embedded cash-flow underwriting and double-entry micro-repayment ledger engine for gig workers.",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class SamplePersonaMetadata(BaseModel):
    sample_name: str
    filename: str
    title: str
    description: str
    transaction_count: int


class UnderwriteJsonPayload(BaseModel):
    sample_name: str | None = Field(
        default=None,
        description="Sample persona key (e.g. 'consistent_rider') when testing built-in CSVs",
    )
    transactions: list[UPITransaction] | None = Field(
        default=None,
        description="Normalized JSON array of UPI transactions",
    )
    requested_amount_paise: int = Field(..., gt=0, description="Requested principal in paise")
    tenure_days: Literal[60, 90, 120] = Field(
        default=90, description="Repayment tenure in days (60, 90, or 120)"
    )
    apr_bps: int = Field(default=DEFAULT_APR_BPS, ge=0, description="Annual rate in basis points")


class UnderwriteResponse(BaseModel):
    features: CashFlowFeatures
    pd_score: float
    approved: bool
    requested_amount_paise: int
    max_limit_paise: int
    tenure_days: Literal[60, 90, 120]
    apr_bps: int
    daily_installment_paise: int
    shap_drivers: list[SHAPDriver]
    explanation: str


class DisburseLoanRequest(BaseModel):
    borrower_id: str = Field(..., min_length=1)
    principal_paise: int = Field(..., gt=0)
    tenure_days: int = Field(..., gt=0)
    pd_score: float = Field(..., ge=0.0, le=1.0)
    apr_bps: int = Field(default=DEFAULT_APR_BPS, ge=0)
    shap_reasons: list[dict[str, Any]] | None = None
    idempotency_key: str | None = None


class ScheduleRowResponse(BaseModel):
    id: str
    day_number: int
    due_date: date
    principal_due_paise: int
    interest_due_paise: int
    total_due_paise: int
    status: str
    retry_count: int


class DisburseLoanResponse(BaseModel):
    loan_id: str
    borrower_id: str
    status: str
    principal_paise: int
    apr_bps: int
    tenure_days: int
    daily_installment_paise: int
    daily_debit_paise: int
    transaction_group_id: str
    duplicate: bool
    repayment_schedule: list[ScheduleRowResponse]


class CollectInstallmentRequest(BaseModel):
    idempotency_key: str = Field(..., min_length=1)
    simulate_failure: bool = False
    day_number: int | None = Field(default=None, ge=1)


class CollectInstallmentResponse(BaseModel):
    loan_id: str
    loan_status: str
    installment: ScheduleRowResponse
    receipt: CollectionReceipt


class LedgerEntryResponse(BaseModel):
    id: str
    transaction_group_id: str
    idempotency_key: str
    account_id: str
    account_owner_type: str
    account_owner_id: str
    entry_type: str
    amount_paise: int
    created_at: datetime


class LoanDetailResponse(BaseModel):
    loan: dict[str, Any]
    balances: dict[str, int]
    repayment_schedule: list[ScheduleRowResponse]
    ledger_entries: list[LedgerEntryResponse]


def _validate_uuid(raw_id: str, label: str = "loan_id") -> str:
    try:
        return str(uuid.UUID(str(raw_id)))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid UUID for {label}: {raw_id}") from exc


def _resolve_sample_transactions(sample_name: str) -> list[UPITransaction]:
    key = sample_name.strip().lower().removesuffix(".csv")
    meta = SAMPLE_PERSONAS.get(key)
    if meta is None:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown sample_name '{sample_name}'. Valid options: {list(SAMPLE_PERSONAS.keys())}",
        )
    csv_path = DATA_DIR / meta["filename"]
    if not csv_path.exists():
        raise HTTPException(status_code=404, detail=f"Sample CSV file missing: {csv_path.name}")
    return parse_csv_to_transactions(csv_path.read_bytes())


def _fetch_schedule_rows(loan_id: str) -> list[ScheduleRowResponse]:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, day_number, due_date, principal_due_paise, interest_due_paise, status, retry_count
                FROM repayment_schedule
                WHERE loan_id = %s
                ORDER BY day_number ASC;
                """,
                (loan_id,),
            )
            rows = cur.fetchall()
    return [
        ScheduleRowResponse(
            id=str(r["id"]),
            day_number=int(r["day_number"]),
            due_date=r["due_date"],
            principal_due_paise=int(r["principal_due_paise"]),
            interest_due_paise=int(r["interest_due_paise"]),
            total_due_paise=int(r["principal_due_paise"]) + int(r["interest_due_paise"]),
            status=str(r["status"]),
            retry_count=int(r["retry_count"]),
        )
        for r in rows
    ]


@app.get("/health")
def health_check() -> dict[str, Any]:
    """Verify LightGBM calibrated model artifact is loaded and Neon PostgreSQL responds to SELECT 1."""
    try:
        artifact, _ = _load_bundle(str(DEFAULT_MODEL_PATH.resolve()))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"ML model unavailable: {exc}") from exc

    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 AS ok;")
                db_row = cur.fetchone()
                db_ok = bool(db_row and int(db_row["ok"]) == 1)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Database check failed: {exc}") from exc

    return {
        "status": "ok",
        "model_loaded": True,
        "model_features": artifact.get("features", []),
        "database_ok": db_ok,
    }


@app.get("/samples", response_model=list[SamplePersonaMetadata])
def list_samples() -> list[SamplePersonaMetadata]:
    """Return metadata for the 4 built-in 90-day gig-worker sample CSV personas."""
    items: list[SamplePersonaMetadata] = []
    for key, meta in SAMPLE_PERSONAS.items():
        csv_path = DATA_DIR / meta["filename"]
        txn_count = 0
        if csv_path.exists():
            # Subtract 1 for header line among non-empty lines
            lines = [ln for ln in csv_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            txn_count = max(len(lines) - 1, 0)
        items.append(
            SamplePersonaMetadata(
                sample_name=key,
                filename=meta["filename"],
                title=meta["title"],
                description=meta["description"],
                transaction_count=txn_count,
            )
        )
    return items


@app.get("/samples/{sample_name}/csv")
def download_sample_csv(sample_name: str) -> Response:
    """Return the requested sample persona CSV from backend/data/ as a downloadable attachment."""
    key = sample_name.strip().lower().removesuffix(".csv")
    meta = SAMPLE_PERSONAS.get(key)
    if meta is None:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown sample_name '{sample_name}'. Valid options: {list(SAMPLE_PERSONAS.keys())}",
        )
    csv_path = DATA_DIR / meta["filename"]
    if not csv_path.exists():
        raise HTTPException(status_code=404, detail=f"Sample CSV file missing: {csv_path.name}")
    return Response(
        content=csv_path.read_bytes(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{meta["filename"]}"'},
    )


@app.post("/underwrite", response_model=UnderwriteResponse)
async def underwrite_worker(request: Request) -> UnderwriteResponse:
    """Underwrite a gig worker from sample_name, CSV file upload, or JSON UPITransaction list."""
    content_type = request.headers.get("content-type", "").lower()
    query_params = request.query_params

    txns: list[UPITransaction] | None = None
    requested_amount_paise: int | None = None
    tenure_days_raw: int | str | None = None
    apr_bps: int = DEFAULT_APR_BPS

    if "multipart/form-data" in content_type or "application/x-www-form-urlencoded" in content_type:
        form = await request.form()
        upload = form.get("file") or form.get("csv_file")
        sample_name = form.get("sample_name") or query_params.get("sample_name")
        txns_json = form.get("transactions")

        req_amt_raw = form.get("requested_amount_paise") or query_params.get(
            "requested_amount_paise"
        )
        tenure_days_raw = form.get("tenure_days") or query_params.get("tenure_days") or 90
        apr_raw = form.get("apr_bps") or query_params.get("apr_bps")
        if apr_raw is not None and str(apr_raw).strip() != "":
            apr_bps = int(str(apr_raw))

        if req_amt_raw is None or str(req_amt_raw).strip() == "":
            raise HTTPException(status_code=422, detail="requested_amount_paise is required")
        try:
            requested_amount_paise = int(str(req_amt_raw))
        except ValueError as exc:
            raise HTTPException(
                status_code=422, detail="requested_amount_paise must be an integer"
            ) from exc

        if upload is not None and hasattr(upload, "read"):
            csv_bytes = await upload.read()  # type: ignore[misc]
            try:
                txns = parse_csv_to_transactions(csv_bytes)
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Invalid CSV file: {exc}") from exc
        elif isinstance(sample_name, str) and sample_name.strip():
            txns = _resolve_sample_transactions(sample_name)
        elif isinstance(txns_json, str) and txns_json.strip():
            try:
                txns = TypeAdapter(list[UPITransaction]).validate_json(txns_json)
            except ValidationError as exc:
                raise HTTPException(status_code=422, detail=exc.errors()) from exc
    else:
        raw_body = await request.body()
        body_dict: dict[str, Any] = {}
        if raw_body.strip():
            try:
                parsed = json.loads(raw_body)
                if not isinstance(parsed, dict):
                    raise HTTPException(status_code=422, detail="JSON body must be an object")
                body_dict = parsed
            except json.JSONDecodeError as exc:
                raise HTTPException(status_code=400, detail=f"Malformed JSON: {exc}") from exc

        for q_key in ("sample_name", "requested_amount_paise", "tenure_days", "apr_bps"):
            if q_key not in body_dict and q_key in query_params:
                body_dict[q_key] = query_params[q_key]

        try:
            payload = UnderwriteJsonPayload.model_validate(body_dict)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.errors()) from exc

        requested_amount_paise = payload.requested_amount_paise
        tenure_days_raw = payload.tenure_days
        apr_bps = payload.apr_bps

        if payload.transactions is not None:
            txns = payload.transactions
        elif payload.sample_name:
            txns = _resolve_sample_transactions(payload.sample_name)

    if requested_amount_paise is None or requested_amount_paise <= 0:
        raise HTTPException(status_code=422, detail="requested_amount_paise must be > 0")

    try:
        tenure_int = int(tenure_days_raw) if tenure_days_raw is not None else 90
        tenure_days: Literal[60, 90, 120] = TypeAdapter(Literal[60, 90, 120]).validate_python(
            tenure_int
        )
    except (ValueError, ValidationError) as exc:
        raise HTTPException(
            status_code=422, detail="tenure_days must be one of 60, 90, or 120"
        ) from exc

    if not txns:
        raise HTTPException(
            status_code=400,
            detail="Provide a non-empty transaction source via sample_name, uploaded CSV file, or transactions list.",
        )

    features = extract_cashflow_features(txns)
    score_result = score_worker_cashflow(
        features,
        requested_amount_paise=requested_amount_paise,
    )
    daily_installment_paise, _ = calculate_daily_installment_paise(
        principal_paise=requested_amount_paise,
        apr_bps=apr_bps,
        tenure_days=tenure_days,
    )
    explanation = generate_borrower_explanation(
        features=features,
        score_result=score_result,
        requested_amount_paise=requested_amount_paise,
    )

    return UnderwriteResponse(
        features=features,
        pd_score=score_result.pd_score,
        approved=score_result.approved,
        requested_amount_paise=requested_amount_paise,
        max_limit_paise=score_result.max_limit_paise,
        tenure_days=tenure_days,
        apr_bps=apr_bps,
        daily_installment_paise=daily_installment_paise,
        shap_drivers=score_result.top_shap_drivers,
        explanation=explanation,
    )


@app.post("/loans/disburse", response_model=DisburseLoanResponse)
def disburse_loan_endpoint(payload: DisburseLoanRequest) -> DisburseLoanResponse:
    """Disburse an approved micro-loan atomically into Neon PostgreSQL and return its schedule."""
    receipt = disburse_loan(
        borrower_id=payload.borrower_id,
        principal_paise=payload.principal_paise,
        apr_bps=payload.apr_bps,
        tenure_days=payload.tenure_days,
        pd_score=payload.pd_score,
        shap_reasons=payload.shap_reasons,
        idempotency_key=payload.idempotency_key,
    )
    schedule_rows = _fetch_schedule_rows(receipt.loan_id)
    return DisburseLoanResponse(
        loan_id=receipt.loan_id,
        borrower_id=receipt.borrower_id,
        status=receipt.status,
        principal_paise=receipt.principal_paise,
        apr_bps=payload.apr_bps,
        tenure_days=receipt.tenure_days,
        daily_installment_paise=receipt.daily_debit_paise,
        daily_debit_paise=receipt.daily_debit_paise,
        transaction_group_id=receipt.transaction_group_id,
        duplicate=receipt.duplicate,
        repayment_schedule=schedule_rows,
    )


@app.post("/loans/{loan_id}/collect", response_model=CollectInstallmentResponse)
def collect_loan_installment_endpoint(
    loan_id: str,
    payload: CollectInstallmentRequest,
) -> CollectInstallmentResponse:
    """Collect the next (or specified) daily installment with row locking and idempotency."""
    valid_loan_id = _validate_uuid(loan_id)
    simulated_balance = 0 if payload.simulate_failure else 100_000_000_00

    try:
        receipt = collect_daily_installment(
            loan_id=valid_loan_id,
            day_number=payload.day_number,
            simulated_balance_paise=simulated_balance,
            idempotency_key=payload.idempotency_key,
        )
    except ValueError as exc:
        msg = str(exc)
        status_code = 404 if "not found" in msg.lower() else 400
        raise HTTPException(status_code=status_code, detail=msg) from exc

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, day_number, due_date, principal_due_paise, interest_due_paise, status, retry_count
                FROM repayment_schedule
                WHERE loan_id = %s AND day_number = %s;
                """,
                (valid_loan_id, receipt.day_number),
            )
            sched = cur.fetchone()

    if sched is None:
        raise HTTPException(status_code=404, detail="Installment row not found after collection")

    installment = ScheduleRowResponse(
        id=str(sched["id"]),
        day_number=int(sched["day_number"]),
        due_date=sched["due_date"],
        principal_due_paise=int(sched["principal_due_paise"]),
        interest_due_paise=int(sched["interest_due_paise"]),
        total_due_paise=int(sched["principal_due_paise"]) + int(sched["interest_due_paise"]),
        status=str(sched["status"]),
        retry_count=int(sched["retry_count"]),
    )
    return CollectInstallmentResponse(
        loan_id=valid_loan_id,
        loan_status=receipt.loan_status,
        installment=installment,
        receipt=receipt,
    )


@app.get("/loans/{loan_id}", response_model=LoanDetailResponse)
def get_loan_detail(loan_id: str) -> LoanDetailResponse:
    """Return loan metadata, borrower/pool balances, repayment schedule, and ledger entries."""
    valid_loan_id = _validate_uuid(loan_id)
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, borrower_id, principal_paise, apr_bps, tenure_days,
                       daily_debit_paise, pd_score, shap_reasons, status, created_at
                FROM loans
                WHERE id = %s;
                """,
                (valid_loan_id,),
            )
            loan_row = cur.fetchone()
            if loan_row is None:
                raise HTTPException(status_code=404, detail=f"Loan {valid_loan_id} not found")

            borrower_id = str(loan_row["borrower_id"])

            # Account net balances:
            # - BORROWER receivable balance = DEBIT - CREDIT (outstanding principal receivable)
            # - LENDER_POOL net movement    = DEBIT - CREDIT (repayments received minus disbursements)
            # - INTEREST_INCOME earned      = CREDIT - DEBIT
            cur.execute(
                """
                SELECT
                    a.owner_type,
                    a.owner_id,
                    COALESCE(SUM(CASE WHEN le.entry_type = 'DEBIT' THEN le.amount_paise ELSE 0 END), 0) AS debit_paise,
                    COALESCE(SUM(CASE WHEN le.entry_type = 'CREDIT' THEN le.amount_paise ELSE 0 END), 0) AS credit_paise
                FROM accounts a
                LEFT JOIN ledger_entries le ON le.account_id = a.id
                WHERE (a.owner_type = 'BORROWER' AND a.owner_id = %s)
                   OR (a.owner_type IN ('LENDER_POOL', 'INTEREST_INCOME') AND a.owner_id = 'SYSTEM')
                GROUP BY a.owner_type, a.owner_id;
                """,
                (borrower_id,),
            )
            bal_rows = cur.fetchall()

            cur.execute(
                """
                SELECT id, day_number, due_date, principal_due_paise, interest_due_paise, status, retry_count
                FROM repayment_schedule
                WHERE loan_id = %s
                ORDER BY day_number ASC;
                """,
                (valid_loan_id,),
            )
            sched_rows = cur.fetchall()

            # All balanced double-entry legs for transaction groups involving this borrower's account
            cur.execute(
                """
                SELECT
                    le.id,
                    le.transaction_group_id,
                    le.idempotency_key,
                    le.account_id,
                    a.owner_type AS account_owner_type,
                    a.owner_id AS account_owner_id,
                    le.entry_type,
                    le.amount_paise,
                    le.created_at
                FROM ledger_entries le
                JOIN accounts a ON a.id = le.account_id
                WHERE le.transaction_group_id IN (
                    SELECT DISTINCT le2.transaction_group_id
                    FROM ledger_entries le2
                    JOIN accounts a2 ON a2.id = le2.account_id
                    WHERE a2.owner_type = 'BORROWER' AND a2.owner_id = %s
                )
                ORDER BY le.created_at ASC, le.transaction_group_id ASC, le.entry_type DESC;
                """,
                (borrower_id,),
            )
            entry_rows = cur.fetchall()

    borrower_receivable = 0
    lender_pool_net = 0
    interest_income = 0
    for b in bal_rows:
        otype = str(b["owner_type"])
        dr = int(b["debit_paise"])
        cr = int(b["credit_paise"])
        if otype == "BORROWER":
            borrower_receivable = dr - cr
        elif otype == "LENDER_POOL":
            lender_pool_net = dr - cr
        elif otype == "INTEREST_INCOME":
            interest_income = cr - dr

    shap_val = loan_row["shap_reasons"]
    if isinstance(shap_val, str):
        try:
            shap_val = json.loads(shap_val)
        except json.JSONDecodeError:
            pass

    loan_summary = {
        "id": str(loan_row["id"]),
        "borrower_id": borrower_id,
        "principal_paise": int(loan_row["principal_paise"]),
        "apr_bps": int(loan_row["apr_bps"]),
        "tenure_days": int(loan_row["tenure_days"]),
        "daily_debit_paise": int(loan_row["daily_debit_paise"]),
        "pd_score": float(loan_row["pd_score"]),
        "shap_reasons": shap_val,
        "status": str(loan_row["status"]),
        "created_at": loan_row["created_at"].isoformat()
        if hasattr(loan_row["created_at"], "isoformat")
        else str(loan_row["created_at"]),
    }

    schedule_out = [
        ScheduleRowResponse(
            id=str(r["id"]),
            day_number=int(r["day_number"]),
            due_date=r["due_date"],
            principal_due_paise=int(r["principal_due_paise"]),
            interest_due_paise=int(r["interest_due_paise"]),
            total_due_paise=int(r["principal_due_paise"]) + int(r["interest_due_paise"]),
            status=str(r["status"]),
            retry_count=int(r["retry_count"]),
        )
        for r in sched_rows
    ]

    entries_out = [
        LedgerEntryResponse(
            id=str(e["id"]),
            transaction_group_id=str(e["transaction_group_id"]),
            idempotency_key=str(e["idempotency_key"]),
            account_id=str(e["account_id"]),
            account_owner_type=str(e["account_owner_type"]),
            account_owner_id=str(e["account_owner_id"]),
            entry_type=str(e["entry_type"]),
            amount_paise=int(e["amount_paise"]),
            created_at=e["created_at"],
        )
        for e in entry_rows
    ]

    return LoanDetailResponse(
        loan=loan_summary,
        balances={
            "borrower_outstanding_principal_paise": borrower_receivable,
            "lender_pool_net_paise": lender_pool_net,
            "interest_income_paise": interest_income,
        },
        repayment_schedule=schedule_out,
        ledger_entries=entries_out,
    )


@app.get("/ledger/audit", response_model=LedgerAuditResult)
def audit_ledger_endpoint() -> LedgerAuditResult:
    """Verify global and per-transaction-group double-entry zero-sum invariant."""
    return audit_ledger()
