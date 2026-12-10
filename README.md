# Okredit

**Embedded Cash-Flow Underwriting & Double-Entry Daily Micro-Repayment Ledger for Gig Workers**

[![Live Demo](https://img.shields.io/badge/Live_Demo-Vercel-0f172a?style=flat-square)](https://your-okredit-app.vercel.app)
[![API Docs](https://img.shields.io/badge/API_Docs-FastAPI_Swagger-059669?style=flat-square)](https://your-okredit-api.onrender.com/docs)

> **Live Links** *(replace placeholders after deploying to Vercel & Render)*:
> - **[Live Demo (Vercel Frontend)](https://your-okredit-app.vercel.app)**
> - **[API Docs (Render FastAPI `/docs`)](https://your-okredit-api.onrender.com/docs)**

---

## Overview

Traditional credit bureau scores exclude millions of delivery riders and cab drivers whose earnings arrive daily via UPI. **Okredit** is an API-first cash-flow underwriting engine and ACID double-entry micro-repayment ledger built for gig platforms:

1. **Ingests 90-day UPI cash flows** (via CSV statements or raw JSON transaction arrays) strictly in integer paise (`1 INR = 100 paise`).
2. **Underwrites borrowers in milliseconds** using a monotone-constrained, Platt-calibrated LightGBM model with exact **TreeSHAP** feature attributions and deterministic plain-English explanations.
3. **Disburses & collects daily AutoPay micro-installments** on **Neon PostgreSQL**, enforcing zero-sum double-entry accounting (`SUM(DEBIT) == SUM(CREDIT)`), `SELECT ... FOR UPDATE` row locking, idempotent collection keys, and `ACTIVE -> GRACE (up to 3 days) -> OVERDUE -> CLOSED` state transitions.

---

## Architecture

```mermaid
flowchart LR
    A["UPI CSV / JSON Adapter<br/>(90-Day Paise Normalization)"] --> B["LightGBM + TreeSHAP Scorer<br/>(Calibrated PD & Max Limit)"]
    B --> C["FastAPI Engine<br/>(Underwriting & Ledger API)"]
    C --> D["Neon PostgreSQL 18<br/>(ACID Double-Entry Ledger)"]
    C <--> E["Next.js 16 Frontend<br/>(Borrower & Risk Ops Modes)"]
```

---

## Key Engineering Highlights & Verified Metrics

- **Calibrated LightGBM + TreeSHAP Underwriting (`backend/ml/`)**
  - Trained on `150,000` consumer credit records (`80/20` stratified split; `30,000`-borrower holdout) with leak-free training-fold median imputation and monotone risk constraints.
  - **Holdout Metrics**: **`0.8501` ROC-AUC**, **`0.3676` PR-AUC**, **`0.0505` Brier Score** (mean predicted PD `6.62%` vs. actual holdout default rate `6.68%`).
  - Binary-searches a model-consistent `max_limit_paise` up to the `pd_score < 0.18` approval cutoff and generates deterministic, hallucination-free 3-sentence borrower explanations from the top 3 TreeSHAP drivers.
- **Zero-Float Integer-Paise Double-Entry Ledger (`backend/app/ledger.py`)**
  - All monetary columns (`principal_paise`, `daily_debit_paise`, `amount_paise`) are stored as PostgreSQL `BIGINT` paise—eliminating IEEE-754 floating-point drift.
  - Reducing-balance daily amortization (`Decimal` math) applies an exact final-day paisa remainder adjustment so `SUM(principal_due_paise) == principal_paise` to the single paisa.
  - Every disbursement and repayment writes balanced `DEBIT` and `CREDIT` legs across `BORROWER`, `LENDER_POOL`, and `INTEREST_INCOME` accounts under a shared `transaction_group_id`, verified via `GET /ledger/audit`.
- **Pessimistic Locking & Multi-Thread Concurrency Safety (`backend/tests/test_api_concurrency.py`)**
  - `collect_daily_installment` acquires hierarchical `SELECT ... FOR UPDATE` locks (`loans` -> `repayment_schedule`) and enforces `idempotency_key UNIQUE` checks inside a single ACID transaction.
  - Verified against live **Neon PostgreSQL** under a 5-worker `ThreadPoolExecutor` firing simultaneous `POST /loans/{loan_id}/collect` requests with an identical `idempotency_key`: `1 PAID` + `4 DUPLICATE` (`HTTP 200`), zero duplicate debits, and `Debits == Credits`.
- **Dual-Persona Next.js UI (`frontend/`)**
  - **Borrower Mode**: Guided 3-step mobile-first flow in `₹` (4 gig-worker personas + sample CSV download & custom CSV drag-and-drop upload, `₹1,000–₹15,000` slider, `60/90/120`-day plans, live AutoPay simulator with 3-day Grace & Overdue recovery).
  - **Risk Ops Mode**: Calibrated PD & limit KPIs, horizontal TreeSHAP attribution chart, 90-day cash-flow telemetry strip, scrollable double-entry ledger table, and 1-click zero-sum balance verification.

---

## Repository Structure

```text
okredit/
├── .github/workflows/ci.yml        # GitHub Actions CI (Python 3.11 Pytest + Node 20 Next.js build)
├── render.yaml                     # Render Blueprint for FastAPI deployment
├── backend/
│   ├── app/
│   │   ├── adapters/upi_parser.py  # CSV/JSON UPI parser & 90-day CashFlowFeatures extractor
│   │   ├── db/schema.sql           # PostgreSQL double-entry ledger DDL
│   │   ├── db/init_db.py           # Pure-Python pg8000 TLS adapter & schema initializer
│   │   ├── explainer.py            # Deterministic TreeSHAP -> plain-English explainer
│   │   ├── ledger.py               # Amortization, atomic disbursement, locked daily collection, audit
│   │   └── main.py                 # FastAPI endpoints & CORS middleware
│   ├── data/                       # Sample 90-day gig-worker CSVs & generator script
│   ├── ml/                         # train.py, scorer.py, and calibrated model.joblib
│   └── tests/                      # Unit, ML, live Neon ledger, and 5-thread concurrency tests
└── frontend/                       # Next.js + TypeScript + Tailwind CSS Borrower & Risk Ops app
```

---

## Local Setup

### 1. Backend (FastAPI + Neon PostgreSQL)

```bash
# Create & activate virtual environment
python -m venv backend/.venv
# Windows PowerShell:
backend\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
# macOS / Linux:
# source backend/.venv/bin/activate && pip install -r backend/requirements.txt

# Configure backend/.env with your Neon PostgreSQL connection string:
# DATABASE_URL=postgresql://<user>:<password>@<endpoint>.neon.tech/<dbname>?sslmode=require

# Initialize PostgreSQL tables
backend\.venv\Scripts\python.exe backend/app/db/init_db.py

# Start FastAPI server at http://localhost:8000 (Swagger docs at /docs)
backend\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --reload --host 0.0.0.0 --port 8000
```

### 2. Frontend (Next.js + Tailwind CSS)

```bash
cd frontend
npm install

# Optional: configure frontend/.env.local (defaults to http://localhost:8000)
# NEXT_PUBLIC_API_URL=http://localhost:8000

npm run dev
# Open http://localhost:3000 (on Windows PowerShell with strict script policy, use: npm.cmd run dev)
```

### 3. Running Tests

```bash
# Offline parser & ML underwriting tests (no database required)
backend\.venv\Scripts\python.exe -m pytest backend/tests/test_upi_parser.py backend/tests/test_ml_scorer.py -v

# Full suite including live Neon PostgreSQL double-entry ledger & 5-thread concurrency tests
backend\.venv\Scripts\python.exe -m pytest backend/tests -v
```

---

## Deployment (Render + Vercel)

1. **Backend on Render**: Connect the repository as a Blueprint (`render.yaml`) and set `DATABASE_URL` (your pooled Neon connection string) and `FRONTEND_URL` (your Vercel domain).
2. **Frontend on Vercel**: Import the repository with **Root Directory** set to `frontend` and set `NEXT_PUBLIC_API_URL` to your Render service URL (e.g., `https://okredit-api.onrender.com`).
