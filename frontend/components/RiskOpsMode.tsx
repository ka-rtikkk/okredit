"use client";

import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  ArrowDownRight,
  ArrowUpRight,
  CheckCircle2,
  RefreshCw,
  Scale,
  ShieldAlert,
  TrendingDown,
  TrendingUp,
} from "lucide-react";
import type { SharedState } from "@/app/page";
import { api, type AuditResult } from "@/lib/api";
import { ACCOUNT_LABELS, SHAP_LABELS, inr, pct } from "@/lib/format";
import { Badge, Button, Card, Notice } from "@/components/ui";

const QUICK_PERSONAS: Array<{ key: string; label: string }> = [
  { key: "consistent_rider", label: "Steady Rider" },
  { key: "volatile_driver", label: "Volatile Driver" },
  { key: "high_bounce_risk", label: "High Bounce" },
  { key: "new_worker", label: "New Worker" },
];

export default function RiskOpsMode(s: SharedState) {
  const [audit, setAudit] = useState<AuditResult | null>(null);
  const [busyAudit, setBusyAudit] = useState(false);
  const [busyQuick, setBusyQuick] = useState<string | null>(null);
  const [busyRefreshLoan, setBusyRefreshLoan] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const runAudit = useCallback(async () => {
    setBusyAudit(true);
    setError(null);
    try {
      setAudit(await api.audit());
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyAudit(false);
    }
  }, []);

  useEffect(() => {
    if (s.apiOnline) {
      void runAudit();
    }
  }, [s.apiOnline, s.loan?.ledger_entries.length, runAudit]);

  const quickUnderwrite = async (sampleKey: string) => {
    setBusyQuick(sampleKey);
    setError(null);
    try {
      s.setSelectedSample(sampleKey);
      s.setUploadedFile(null);
      const res = await api.underwriteSample(sampleKey, s.amountRupees * 100, s.tenure);
      s.setResult(res);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyQuick(null);
    }
  };

  const refreshLoan = async () => {
    if (!s.loan) return;
    setBusyRefreshLoan(true);
    setError(null);
    try {
      s.setLoan(await api.loan(s.loan.loan.id));
      await runAudit();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyRefreshLoan(false);
    }
  };

  const maxAbsShap = s.result
    ? Math.max(...s.result.shap_drivers.map((d) => Math.abs(d.shap_value)), 0.25)
    : 1;

  const entries = s.loan ? [...s.loan.ledger_entries].reverse() : [];

  return (
    <div className="space-y-6">
      {error && <Notice tone="rose">{error}</Notice>}

      {/* Quick Underwriting Switcher for Risk Analysts */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-200 bg-white px-4 py-3 shadow-sm">
        <div className="flex items-center gap-2 text-xs text-slate-600">
          <Activity className="h-4 w-4 text-emerald-600" />
          <span className="font-semibold text-slate-800">Quick Evaluate Persona</span>
          <span className="hidden text-slate-400 sm:inline">
            ({inr(s.amountRupees * 100)} · {s.tenure}d)
          </span>
        </div>
        <div className="flex flex-wrap gap-2">
          {QUICK_PERSONAS.map((p) => {
            const active = !s.uploadedFile && s.selectedSample === p.key && Boolean(s.result);
            return (
              <Button
                key={p.key}
                variant={active ? "primary" : "secondary"}
                loading={busyQuick === p.key}
                disabled={!s.apiOnline || Boolean(busyQuick)}
                onClick={() => void quickUnderwrite(p.key)}
                className="px-3 py-1.5 text-xs"
              >
                {p.label}
              </Button>
            );
          })}
        </div>
      </div>

      {/* Top KPI Row */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Card>
          <p className="text-xs font-medium text-slate-500">Underwriting Decision</p>
          {s.result ? (
            <div className="mt-2 flex items-center justify-between">
              <span
                className={`text-xl font-bold ${
                  s.result.approved ? "text-emerald-700" : "text-rose-700"
                }`}
              >
                {s.result.approved ? "Approved" : "Declined"}
              </span>
              <span
                className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ring-1 ${
                  s.result.approved
                    ? "bg-emerald-50 text-emerald-700 ring-emerald-200"
                    : "bg-rose-50 text-rose-700 ring-rose-200"
                }`}
              >
                {inr(s.result.requested_amount_paise)}
              </span>
            </div>
          ) : (
            <p className="mt-2 text-sm font-medium text-slate-400">No evaluation run yet</p>
          )}
          <p className="mt-1.5 text-xs text-slate-500">
            {s.result ? `${s.result.tenure_days}-day daily plan` : "Select a persona above or in Borrower Mode"}
          </p>
        </Card>

        <Card>
          <p className="text-xs font-medium text-slate-500">Calibrated Default Risk (PD)</p>
          {s.result ? (
            <>
              <p
                className={`mt-2 text-2xl font-bold ${
                  s.result.pd_score < 0.18 ? "text-slate-900" : "text-rose-700"
                }`}
              >
                {pct(s.result.pd_score, 2)}
              </p>
              <p className="mt-1 text-xs text-slate-500">Approval cutoff: &lt; 18.00%</p>
            </>
          ) : (
            <>
              <p className="mt-2 text-sm font-medium text-slate-400">—</p>
              <p className="mt-1 text-xs text-slate-500">Platt-calibrated LightGBM</p>
            </>
          )}
        </Card>

        <Card>
          <p className="text-xs font-medium text-slate-500">Max Eligible Credit Limit</p>
          {s.result ? (
            <>
              <p className="mt-2 text-2xl font-bold text-slate-900">{inr(s.result.max_limit_paise)}</p>
              <p className="mt-1 text-xs text-slate-500">
                {s.result.max_limit_paise.toLocaleString("en-IN")} paise
              </p>
            </>
          ) : (
            <>
              <p className="mt-2 text-sm font-medium text-slate-400">—</p>
              <p className="mt-1 text-xs text-slate-500">Model-consistent PD boundary</p>
            </>
          )}
        </Card>

        <Card>
          <p className="text-xs font-medium text-slate-500">Ledger Audit Status</p>
          {audit ? (
            <>
              <div className="mt-2 flex items-center gap-1.5">
                {audit.is_balanced ? (
                  <CheckCircle2 className="h-5 w-5 text-emerald-600" />
                ) : (
                  <ShieldAlert className="h-5 w-5 text-rose-600" />
                )}
                <span
                  className={`text-base font-bold ${
                    audit.is_balanced ? "text-emerald-700" : "text-rose-700"
                  }`}
                >
                  {audit.is_balanced ? "Balanced" : "Imbalance Detected"}
                </span>
              </div>
              <p className="mt-1 text-xs text-slate-500">
                {audit.entry_count} entries across {audit.transaction_group_count} groups
              </p>
            </>
          ) : (
            <>
              <p className="mt-2 text-sm font-medium text-slate-400">Checking ledger…</p>
              <p className="mt-1 text-xs text-slate-500">Zero-sum invariant check</p>
            </>
          )}
        </Card>
      </div>

      {/* Why This Decision Was Made (TreeSHAP Horizontal Bar Chart + Cash-Flow Signals) */}
      <Card>
        <div className="flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <h2 className="text-base font-bold text-slate-900">Why This Decision Was Made</h2>
            <p className="text-xs text-slate-500">
              Top 3 TreeSHAP feature attributions showing what lowered vs. raised default risk
            </p>
          </div>
          {s.result && (
            <div className="flex items-center gap-4 text-xs font-medium">
              <span className="inline-flex items-center gap-1.5 text-emerald-700">
                <span className="h-2.5 w-2.5 rounded-full bg-emerald-500" /> Lowered Risk
              </span>
              <span className="inline-flex items-center gap-1.5 text-rose-700">
                <span className="h-2.5 w-2.5 rounded-full bg-rose-500" /> Raised Risk
              </span>
            </div>
          )}
        </div>

        {!s.result ? (
          <div className="mt-5 rounded-xl border border-dashed border-slate-300 bg-slate-50/50 p-8 text-center text-sm text-slate-500">
            Run an underwriting check in Borrower Mode (or click one of the Quick Evaluate Persona buttons above) to inspect the TreeSHAP feature drivers.
          </div>
        ) : (
          <>
            <div className="mt-5 space-y-4">
              {s.result.shap_drivers.map((d) => {
                const raised = d.shap_value >= 0;
                const widthPct = Math.max(8, Math.round((Math.abs(d.shap_value) / maxAbsShap) * 100));
                const friendlyLabel = SHAP_LABELS[d.feature] ?? d.cashflow_signal;
                return (
                  <div key={d.feature} className="rounded-xl border border-slate-200/80 bg-slate-50/60 p-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        {raised ? (
                          <TrendingUp className="h-4 w-4 text-rose-600" />
                        ) : (
                          <TrendingDown className="h-4 w-4 text-emerald-600" />
                        )}
                        <span className="text-sm font-bold text-slate-900">{friendlyLabel}</span>
                      </div>
                      <span
                        className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-semibold ring-1 ${
                          raised
                            ? "bg-rose-50 text-rose-700 ring-rose-200"
                            : "bg-emerald-50 text-emerald-700 ring-emerald-200"
                        }`}
                      >
                        {raised ? "Raised Risk" : "Lowered Risk"} ({d.shap_value >= 0 ? "+" : ""}
                        {d.shap_value.toFixed(3)})
                      </span>
                    </div>

                    <div className="mt-3 h-3 w-full overflow-hidden rounded-full bg-slate-200/80">
                      <div
                        className={`h-full rounded-full transition-all duration-500 ${
                          raised ? "bg-rose-500" : "bg-emerald-500"
                        }`}
                        style={{ width: `${widthPct}%` }}
                      />
                    </div>

                    <p className="mt-2 text-xs leading-relaxed text-slate-600">
                      {d.reason.replace(/INR /g, "₹")}
                    </p>
                  </div>
                );
              })}
            </div>

            {/* Extracted 90-Day Cash-Flow Metrics Strip */}
            <div className="mt-5 grid grid-cols-2 gap-3 border-t border-slate-100 pt-5 sm:grid-cols-3 lg:grid-cols-6">
              <MetricPill label="Avg Monthly Inflow" value={inr(s.result.features.avg_monthly_inflow_paise)} />
              <MetricPill label="Active Earning Days" value={`${s.result.features.active_earning_days_30d} / 30d`} />
              <MetricPill label="Income Volatility (CV)" value={s.result.features.income_cv.toFixed(2)} />
              <MetricPill label="Fixed Outflow Share" value={pct(s.result.features.fixed_outflow_ratio, 1)} />
              <MetricPill label="Lowest EOD Balance" value={inr(s.result.features.min_eod_balance_paise)} />
              <MetricPill label="90-Day UPI Bounces" value={String(s.result.features.bounce_count_90d)} />
            </div>
          </>
        )}
      </Card>

      {/* Double-Entry Ledger & Zero-Sum Audit */}
      <Card>
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <h2 className="text-base font-bold text-slate-900">Double-Entry Ledger &amp; Zero-Sum Audit</h2>
            <p className="text-xs text-slate-500">
              Every disbursement and daily AutoPay posts balanced debit and credit entries in integer paise
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {s.loan && (
              <Button
                variant="secondary"
                loading={busyRefreshLoan}
                onClick={() => void refreshLoan()}
                className="px-3 py-2 text-xs"
              >
                <RefreshCw className="h-3.5 w-3.5" /> Refresh Entries
              </Button>
            )}
            <Button
              loading={busyAudit}
              disabled={!s.apiOnline}
              onClick={() => void runAudit()}
              className="px-4 py-2 text-xs"
            >
              <Scale className="h-4 w-4" />
              Verify Zero-Sum Balance
            </Button>
          </div>
        </div>

        {audit && (
          <div
            className={`mt-4 flex flex-col gap-2 rounded-xl px-4 py-3 text-sm ring-1 sm:flex-row sm:items-center sm:justify-between ${
              audit.is_balanced
                ? "bg-emerald-50 text-emerald-900 ring-emerald-200"
                : "bg-rose-50 text-rose-900 ring-rose-200"
            }`}
          >
            <div className="flex items-center gap-2 font-semibold">
              {audit.is_balanced ? (
                <CheckCircle2 className="h-5 w-5 shrink-0 text-emerald-600" />
              ) : (
                <ShieldAlert className="h-5 w-5 shrink-0 text-rose-600" />
              )}
              <span>
                {audit.is_balanced
                  ? "Balanced (Debits == Credits)"
                  : `Imbalance Detected (${audit.imbalanced_groups.length} groups)`}
              </span>
            </div>
            <div className="text-xs text-slate-700">
              Total Debits: <span className="font-semibold">{inr(audit.total_debit_paise)}</span> (
              {audit.total_debit_paise.toLocaleString("en-IN")} paise) · Total Credits:{" "}
              <span className="font-semibold">{inr(audit.total_credit_paise)}</span> (
              {audit.total_credit_paise.toLocaleString("en-IN")} paise)
            </div>
          </div>
        )}

        {!s.loan ? (
          <div className="mt-5 rounded-xl border border-dashed border-slate-300 bg-slate-50/50 p-8 text-center text-sm text-slate-500">
            Accept an approved offer in <span className="font-semibold text-slate-700">Borrower Mode</span> to disburse a live loan and watch double-entry disbursement and daily AutoPay rows appear here in real time.
          </div>
        ) : (
          <>
            <div className="mt-4 flex flex-wrap items-center justify-between gap-2 rounded-xl bg-slate-50 px-4 py-2.5 text-xs text-slate-600">
              <span>
                Active Loan: <code className="font-mono text-slate-800">{s.loan.loan.id.slice(0, 8)}…</code> ·{" "}
                Outstanding Principal:{" "}
                <strong className="text-slate-900">
                  {inr(s.loan.balances.borrower_outstanding_principal_paise ?? 0)}
                </strong>
              </span>
              <Badge status={s.loan.loan.status} />
            </div>

            <div className="mt-4 max-h-96 overflow-auto rounded-xl border border-slate-200">
              <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
                <thead className="sticky top-0 bg-slate-50 text-slate-600">
                  <tr>
                    <th className="px-4 py-2.5 font-semibold">Account</th>
                    <th className="px-4 py-2.5 font-semibold">Entry Type</th>
                    <th className="px-4 py-2.5 font-semibold">Amount (₹)</th>
                    <th className="px-4 py-2.5 font-semibold">Exact Paise</th>
                    <th className="px-4 py-2.5 font-semibold">Txn Group</th>
                    <th className="px-4 py-2.5 font-semibold">Timestamp</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 bg-white">
                  {entries.map((entry) => {
                    const isDebit = entry.entry_type === "DEBIT";
                    const accLabel = ACCOUNT_LABELS[entry.account_owner_type] ?? entry.account_owner_type;
                    return (
                      <tr key={entry.id} className="hover:bg-slate-50/80">
                        <td className="px-4 py-2.5 font-medium text-slate-900">{accLabel}</td>
                        <td className="px-4 py-2.5">
                          <span
                            className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-semibold ring-1 ${
                              isDebit
                                ? "bg-sky-50 text-sky-700 ring-sky-200"
                                : "bg-emerald-50 text-emerald-700 ring-emerald-200"
                            }`}
                          >
                            {isDebit ? (
                              <ArrowUpRight className="h-3 w-3" />
                            ) : (
                              <ArrowDownRight className="h-3 w-3" />
                            )}
                            {entry.entry_type}
                          </span>
                        </td>
                        <td className="px-4 py-2.5 font-semibold text-slate-900">
                          {inr(entry.amount_paise)}
                        </td>
                        <td className="px-4 py-2.5 font-mono text-slate-600">
                          {entry.amount_paise.toLocaleString("en-IN")} p
                        </td>
                        <td className="px-4 py-2.5 font-mono text-slate-500">
                          {entry.transaction_group_id.slice(0, 8)}
                        </td>
                        <td className="px-4 py-2.5 text-slate-500">
                          {new Date(entry.created_at).toLocaleTimeString("en-IN", {
                            hour: "2-digit",
                            minute: "2-digit",
                            second: "2-digit",
                          })}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </>
        )}
      </Card>
    </div>
  );
}

function MetricPill({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl bg-slate-50 px-3 py-2.5">
      <p className="text-[11px] font-medium text-slate-500">{label}</p>
      <p className="mt-0.5 text-sm font-bold text-slate-900">{value}</p>
    </div>
  );
}
