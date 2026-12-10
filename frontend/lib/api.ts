export const API_URL = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000").replace(/\/$/, "");

export type Tenure = 60 | 90 | 120;

export interface Sample {
  sample_name: string;
  filename: string;
  title: string;
  description: string;
  transaction_count: number;
}

export interface CashFlowFeatures {
  avg_monthly_inflow_paise: number;
  avg_daily_inflow_paise: number;
  active_earning_days_30d: number;
  income_cv: number;
  fixed_outflow_ratio: number;
  min_eod_balance_paise: number;
  bounce_count_90d: number;
}

export interface ShapDriver {
  feature: string;
  cashflow_signal: string;
  feature_value: number;
  shap_value: number;
  direction: "INCREASES_RISK" | "DECREASES_RISK";
  reason: string;
}

export interface UnderwriteResult {
  features: CashFlowFeatures;
  pd_score: number;
  approved: boolean;
  requested_amount_paise: number;
  max_limit_paise: number;
  tenure_days: Tenure;
  apr_bps: number;
  daily_installment_paise: number;
  shap_drivers: ShapDriver[];
  explanation: string;
}

export interface ScheduleRow {
  id: string;
  day_number: number;
  due_date: string;
  principal_due_paise: number;
  interest_due_paise: number;
  total_due_paise: number;
  status: "PENDING" | "PAID" | "FAILED_RETRY" | "WAIVED";
  retry_count: number;
}

export interface DisburseResult {
  loan_id: string;
  status: string;
  daily_installment_paise: number;
  repayment_schedule: ScheduleRow[];
}

export interface CollectionReceipt {
  day_number: number;
  outcome: "PAID" | "INSUFFICIENT_FUNDS" | "DUPLICATE" | "ALREADY_PAID";
  loan_status: string;
  installment_status: string;
  retry_count: number;
  debited_paise: number;
  transaction_group_id: string | null;
}

export interface CollectResult {
  loan_id: string;
  loan_status: string;
  installment: ScheduleRow;
  receipt: CollectionReceipt;
}

export interface LedgerEntry {
  id: string;
  transaction_group_id: string;
  idempotency_key: string;
  account_owner_type: string;
  account_owner_id: string;
  entry_type: "DEBIT" | "CREDIT";
  amount_paise: number;
  created_at: string;
}

export interface LoanDetail {
  loan: {
    id: string;
    borrower_id: string;
    principal_paise: number;
    tenure_days: number;
    daily_debit_paise: number;
    pd_score: number;
    status: "OFFERED" | "ACTIVE" | "GRACE" | "OVERDUE" | "CLOSED" | "DEFAULTED";
  };
  balances: Record<string, number>;
  repayment_schedule: ScheduleRow[];
  ledger_entries: LedgerEntry[];
}

export interface AuditResult {
  is_balanced: boolean;
  total_debit_paise: number;
  total_credit_paise: number;
  transaction_group_count: number;
  entry_count: number;
  imbalanced_groups: unknown[];
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, init);
  } catch {
    throw new Error("We couldn't reach the Okredit server. Please make sure the backend is running.");
  }
  if (!res.ok) {
    let message = `Something went wrong (${res.status}).`;
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body.detail === "string") message = body.detail;
    } catch {
      /* keep default message */
    }
    throw new Error(message);
  }
  return (await res.json()) as T;
}

const json = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const api = {
  health: () => request<{ status: string; database_ok: boolean }>("/health"),
  samples: () => request<Sample[]>("/samples"),
  sampleCsvUrl: (sampleName?: string | null) =>
    `${API_URL}/samples/${encodeURIComponent(sampleName || "new_worker")}/csv`,
  underwriteSample: (sample_name: string, requested_amount_paise: number, tenure_days: Tenure) =>
    request<UnderwriteResult>("/underwrite", json({ sample_name, requested_amount_paise, tenure_days })),
  underwriteFile: (file: File, requested_amount_paise: number, tenure_days: Tenure) => {
    const form = new FormData();
    form.append("file", file);
    form.append("requested_amount_paise", String(requested_amount_paise));
    form.append("tenure_days", String(tenure_days));
    return request<UnderwriteResult>("/underwrite", { method: "POST", body: form });
  },
  disburse: (body: {
    borrower_id: string;
    principal_paise: number;
    tenure_days: number;
    pd_score: number;
    shap_reasons: ShapDriver[];
  }) => request<DisburseResult>("/loans/disburse", json(body)),
  collect: (loanId: string, simulate_failure: boolean) =>
    request<CollectResult>(`/loans/${loanId}/collect`, json({ idempotency_key: newKey(), simulate_failure })),
  loan: (loanId: string) => request<LoanDetail>(`/loans/${loanId}`),
  audit: () => request<AuditResult>("/ledger/audit"),
};

export function newKey(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) return `ui-${crypto.randomUUID()}`;
  return `ui-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}
