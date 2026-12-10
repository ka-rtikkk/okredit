export function inr(paise: number): string {
  const rupees = paise / 100;
  const decimals = paise % 100 === 0 ? 0 : 2;
  return `₹${rupees.toLocaleString("en-IN", { minimumFractionDigits: decimals, maximumFractionDigits: decimals })}`;
}

export function pct(value: number, digits = 1): string {
  return `${(value * 100).toFixed(digits)}%`;
}

export const SHAP_LABELS: Record<string, string> = {
  RevolvingUtilizationOfUnsecuredLines: "Cash Buffer Usage",
  DebtRatio: "Fixed Obligations Load",
  MonthlyIncome: "Income Stability",
  "NumberOfTime30-59DaysPastDueNotWorse": "UPI Bounce Count",
  NumberOfTimes90DaysLate: "Repeated Bounces",
};

export const ACCOUNT_LABELS: Record<string, string> = {
  LENDER_POOL: "Lender Pool",
  BORROWER: "Borrower Receivable",
  INTEREST_INCOME: "Interest Income",
};

type Tone = "emerald" | "amber" | "rose" | "slate" | "sky";

export const TONE_CLASSES: Record<Tone, string> = {
  emerald: "bg-emerald-50 text-emerald-700 ring-emerald-200",
  amber: "bg-amber-50 text-amber-700 ring-amber-200",
  rose: "bg-rose-50 text-rose-700 ring-rose-200",
  slate: "bg-slate-100 text-slate-600 ring-slate-200",
  sky: "bg-sky-50 text-sky-700 ring-sky-200",
};

export const STATUS_BADGES: Record<string, { label: string; tone: Tone }> = {
  ACTIVE: { label: "On Track", tone: "emerald" },
  GRACE: { label: "Grace", tone: "amber" },
  OVERDUE: { label: "Overdue", tone: "rose" },
  CLOSED: { label: "Fully Repaid", tone: "emerald" },
  DEFAULTED: { label: "Defaulted", tone: "rose" },
  OFFERED: { label: "Offered", tone: "sky" },
  PAID: { label: "Paid", tone: "emerald" },
  FAILED_RETRY: { label: "Retrying", tone: "amber" },
  PENDING: { label: "Upcoming", tone: "slate" },
  WAIVED: { label: "Waived", tone: "slate" },
};
