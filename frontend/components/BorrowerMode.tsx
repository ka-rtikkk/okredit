"use client";

import { useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Bike,
  Car,
  CheckCircle2,
  Download,
  FastForward,
  FileSpreadsheet,
  FileUp,
  Sparkles,
  Wallet,
  XCircle,
  type LucideIcon,
} from "lucide-react";
import type { SharedState } from "@/app/page";
import { api, type CollectResult, type Tenure } from "@/lib/api";
import { inr } from "@/lib/format";
import { Badge, Button, Card, Notice } from "@/components/ui";

const PERSONAS: Record<string, { title: string; subtitle: string; detail: string; Icon: LucideIcon }> = {
  consistent_rider: {
    title: "Steady Delivery Rider",
    subtitle: "90 days · Regular daily payouts",
    detail: "Works 6 days/week on Swiggy & Zepto with healthy savings and zero bounces.",
    Icon: Bike,
  },
  volatile_driver: {
    title: "Weekend-Heavy Driver",
    subtitle: "90 days · Variable income",
    detail: "Big airport & outstation surge trips mixed with quiet mid-week gaps.",
    Icon: Car,
  },
  high_bounce_risk: {
    title: "High Bounce History",
    subtitle: "90 days · Risky cash buffer",
    detail: "Multiple stacked loan AutoPays and low end-of-day account balances.",
    Icon: AlertTriangle,
  },
  new_worker: {
    title: "New Worker",
    subtitle: "~15 days gig history · Starter file",
    detail: "Recently started delivery payouts with a clean bounce record so far.",
    Icon: Sparkles,
  },
};

const FALLBACK_SAMPLES = ["consistent_rider", "volatile_driver", "high_bounce_risk", "new_worker"] as const;
const TENURES: Tenure[] = [60, 90, 120];
const QUICK_AMOUNTS = [2000, 3500, 5000, 10000];

type Feedback = { tone: "emerald" | "amber" | "rose" | "sky"; text: string } | null;

function describeCollection(res: CollectResult): Feedback {
  const r = res.receipt;
  if (r.outcome === "PAID") {
    return {
      tone: "emerald",
      text: `Day ${r.day_number} AutoPay of ${inr(r.debited_paise)} was paid smoothly. Thank you!`,
    };
  }
  if (r.outcome === "ALREADY_PAID") {
    return { tone: "emerald", text: "Your loan is completely paid off — nothing left to collect!" };
  }
  if (r.outcome === "INSUFFICIENT_FUNDS") {
    if (res.loan_status === "OVERDUE") {
      return {
        tone: "rose",
        text: `Day ${r.day_number} AutoPay missed again (attempt ${r.retry_count}). Your account is now marked Overdue — making today's payment will bring it right back on track.`,
      };
    }
    return {
      tone: "amber",
      text: `Day ${r.day_number} AutoPay couldn't go through due to low balance. You're in a 3-day Grace period (attempt ${r.retry_count} of 3) with zero late fee.`,
    };
  }
  return { tone: "sky", text: "This payment request was already processed — no duplicate charge was made." };
}

function estimateDailyRupees(amountRupees: number, tenureDays: Tenure): number {
  const dailyRate = 0.24 / 365;
  const factor = Math.pow(1 + dailyRate, tenureDays);
  return Math.round((amountRupees * dailyRate * factor) / (factor - 1));
}

export default function BorrowerMode(s: SharedState) {
  const [step, setStep] = useState<1 | 2 | 3>(s.loan ? 3 : s.result ? 3 : 1);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<Feedback>(null);
  const [dragOver, setDragOver] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);

  const hasSelection = Boolean(s.uploadedFile || s.selectedSample);
  const downloadTarget = s.selectedSample || "new_worker";
  const downloadFilename = `${downloadTarget}.csv`;

  const sourceLabel = s.uploadedFile
    ? `Custom CSV (${s.uploadedFile.name})`
    : s.selectedSample
      ? (PERSONAS[s.selectedSample]?.title ?? s.selectedSample)
      : null;

  const selectPersona = (name: string) => {
    setError(null);
    s.setSelectedSample(name);
    s.setUploadedFile(null);
    s.setResult(null);
    s.setLoan(null);
  };

  const pickFile = (file: File | undefined) => {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith(".csv")) {
      setError("Please choose a .csv UPI or bank statement file.");
      return;
    }
    setError(null);
    s.setUploadedFile(file);
    s.setSelectedSample(null);
    s.setResult(null);
    s.setLoan(null);
    setStep(2);
  };

  const runUnderwrite = async (overrideRupees?: number) => {
    const rupees = overrideRupees ?? s.amountRupees;
    if (overrideRupees !== undefined) {
      s.setAmountRupees(overrideRupees);
    }
    setBusy("underwrite");
    setError(null);
    try {
      const paise = rupees * 100;
      const res = s.uploadedFile
        ? await api.underwriteFile(s.uploadedFile, paise, s.tenure)
        : await api.underwriteSample(s.selectedSample ?? "consistent_rider", paise, s.tenure);
      s.setResult(res);
      s.setLoan(null);
      setFeedback(null);
      setStep(3);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const acceptOffer = async () => {
    if (!s.result) return;
    setBusy("disburse");
    setError(null);
    try {
      const d = await api.disburse({
        borrower_id: `worker-${s.selectedSample ?? "custom"}-${Date.now()}`,
        principal_paise: s.result.requested_amount_paise,
        tenure_days: s.result.tenure_days,
        pd_score: s.result.pd_score,
        shap_reasons: s.result.shap_drivers,
      });
      s.setLoan(await api.loan(d.loan_id));
      setFeedback({
        tone: "emerald",
        text: `${inr(s.result.requested_amount_paise)} has been disbursed to your bank account! Daily AutoPay begins tomorrow.`,
      });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const collect = async (kind: "pay" | "miss" | "ff") => {
    if (!s.loan) return;
    const loanId = s.loan.loan.id;
    setBusy(kind);
    setError(null);
    try {
      if (kind === "ff") {
        let collected = 0;
        let days = 0;
        for (let i = 0; i < 7; i++) {
          const res = await api.collect(loanId, false);
          if (res.receipt.outcome !== "PAID") break;
          collected += res.receipt.debited_paise;
          days += 1;
        }
        setFeedback(
          days > 0
            ? {
                tone: "emerald",
                text: `Fast-forwarded ${days} day${days > 1 ? "s" : ""}: ${inr(collected)} collected cleanly via daily AutoPay.`,
              }
            : { tone: "emerald", text: "All scheduled installments are already paid!" },
        );
      } else {
        setFeedback(describeCollection(await api.collect(loanId, kind === "miss")));
      }
      s.setLoan(await api.loan(loanId));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const startOver = () => {
    s.setResult(null);
    s.setLoan(null);
    setFeedback(null);
    setError(null);
    setStep(1);
  };

  const sampleKeys = s.samples.length > 0 ? s.samples.map((x) => x.sample_name) : [...FALLBACK_SAMPLES];

  return (
    <div className="mx-auto max-w-4xl">
      <Stepper
        step={step}
        canStep2={hasSelection}
        canStep3={Boolean(s.result || s.loan)}
        onNavigate={(target) => setStep(target)}
      />

      {error && (
        <div className="mt-4">
          <Notice tone="rose">{error}</Notice>
        </div>
      )}

      {step === 1 && (
        <Card className="mt-4">
          <div className="flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <h2 className="text-lg font-bold text-slate-900">Step 1 · Choose a Worker Profile</h2>
              <p className="mt-0.5 text-sm text-slate-500">
                Test with one of 4 realistic gig-worker UPI histories, or download, edit, and upload a custom CSV.
              </p>
            </div>
          </div>

          <div className="mt-5 grid gap-5 lg:grid-cols-5">
            {/* Left: 4 Friendly Persona Cards */}
            <div className="grid gap-3 sm:grid-cols-2 lg:col-span-3">
              {sampleKeys.map((sampleKey) => {
                const p = PERSONAS[sampleKey] ?? {
                  title: sampleKey,
                  subtitle: "90 days UPI history",
                  detail: "Sample gig-worker statement",
                  Icon: Wallet,
                };
                const active = !s.uploadedFile && s.selectedSample === sampleKey;
                return (
                  <button
                    key={sampleKey}
                    type="button"
                    onClick={() => selectPersona(sampleKey)}
                    className={`group flex flex-col justify-between rounded-2xl border p-4 text-left transition ${
                      active
                        ? "border-emerald-500 bg-emerald-50/60 ring-2 ring-emerald-500/20"
                        : "border-slate-200 bg-white hover:border-emerald-300 hover:shadow-sm"
                    }`}
                  >
                    <div>
                      <div className="flex items-center justify-between gap-2">
                        <span
                          className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-xl transition ${
                            active ? "bg-emerald-600 text-white" : "bg-slate-100 text-slate-700 group-hover:bg-emerald-50 group-hover:text-emerald-700"
                          }`}
                        >
                          <p.Icon className="h-5 w-5" />
                        </span>
                        {active && (
                          <span className="rounded-full bg-emerald-100 px-2.5 py-0.5 text-xs font-semibold text-emerald-800">
                            Selected
                          </span>
                        )}
                      </div>
                      <p className="mt-3 font-semibold text-slate-900">{p.title}</p>
                      <p className="mt-0.5 text-xs font-medium text-emerald-700">{p.subtitle}</p>
                      <p className="mt-1.5 text-xs leading-relaxed text-slate-500">{p.detail}</p>
                    </div>
                  </button>
                );
              })}
            </div>

            {/* Right: Upload Custom CSV + Download Sample CSV */}
            <div className="flex flex-col justify-between rounded-2xl border border-slate-200 bg-slate-50/70 p-4 lg:col-span-2">
              <div>
                <div className="flex items-center gap-2">
                  <FileSpreadsheet className="h-4 w-4 text-emerald-600" />
                  <h3 className="text-sm font-semibold text-slate-900">Upload Custom CSV</h3>
                </div>
                <p className="mt-1 text-xs text-slate-500">
                  Want to test your own numbers? Download a sample CSV, tweak earnings or bounces, and upload it below.
                </p>

                <div
                  onDragOver={(e) => {
                    e.preventDefault();
                    setDragOver(true);
                  }}
                  onDragLeave={() => setDragOver(false)}
                  onDrop={(e) => {
                    e.preventDefault();
                    setDragOver(false);
                    pickFile(e.dataTransfer.files[0]);
                  }}
                  onClick={() => fileInput.current?.click()}
                  className={`mt-3 flex cursor-pointer flex-col items-center justify-center gap-2 rounded-xl border-2 border-dashed bg-white px-4 py-7 text-center transition ${
                    dragOver
                      ? "border-emerald-500 bg-emerald-50"
                      : s.uploadedFile
                        ? "border-emerald-500 bg-emerald-50/40"
                        : "border-slate-300 hover:border-emerald-400"
                  }`}
                >
                  <FileUp className={`h-7 w-7 ${s.uploadedFile ? "text-emerald-600" : "text-slate-400"}`} />
                  {s.uploadedFile ? (
                    <>
                      <p className="text-sm font-semibold text-emerald-800">{s.uploadedFile.name}</p>
                      <p className="text-xs text-slate-500">Click to replace with another .csv file</p>
                    </>
                  ) : (
                    <>
                      <p className="text-sm font-semibold text-slate-700">Drag &amp; drop a .csv statement</p>
                      <p className="text-xs text-slate-500">or click to browse from your computer</p>
                    </>
                  )}
                  <input
                    ref={fileInput}
                    type="file"
                    accept=".csv,text/csv"
                    className="hidden"
                    onChange={(e) => pickFile(e.target.files?.[0])}
                  />
                </div>
              </div>

              <div className="mt-4 rounded-xl border border-slate-200 bg-white p-3">
                <a
                  href={api.sampleCsvUrl(downloadTarget)}
                  download={downloadFilename}
                  className="inline-flex w-full items-center justify-center gap-2 rounded-lg px-3 py-2 text-xs font-semibold text-emerald-700 transition hover:bg-emerald-50"
                >
                  <Download className="h-4 w-4" />
                  Download Sample CSV ({downloadFilename})
                </a>
              </div>
            </div>
          </div>

          <div className="mt-6 flex flex-col gap-3 border-t border-slate-100 pt-4 sm:flex-row sm:items-center sm:justify-between">
            <p className="text-xs text-slate-500">
              {sourceLabel ? (
                <>
                  Active profile: <span className="font-semibold text-slate-800">{sourceLabel}</span>
                </>
              ) : (
                "Select a worker card or upload a CSV file to continue."
              )}
            </p>
            <Button
              disabled={!hasSelection}
              onClick={() => setStep(2)}
              className="w-full sm:w-auto"
            >
              Continue to Amount &amp; Plan
              <ArrowRight className="h-4 w-4" />
            </Button>
          </div>
        </Card>
      )}

      {step === 2 && (
        <div className="mx-auto max-w-2xl">
          <Card className="mt-4">
            <BackLink onClick={() => setStep(1)} label={sourceLabel ? `Profile: ${sourceLabel} (change)` : "Back to profiles"} />
            <h2 className="mt-3 text-lg font-bold text-slate-900">Step 2 · Pick Amount &amp; Daily Plan</h2>
            <p className="mt-0.5 text-sm text-slate-500">
              Choose an advance that fits your earnings. Small daily AutoPay deductions keep repayments stress-free.
            </p>

            <div className="mt-6 rounded-2xl bg-slate-50 p-5 text-center">
              <p className="text-xs font-medium uppercase tracking-wide text-slate-500">Advance Amount</p>
              <p className="mt-1 text-4xl font-bold tracking-tight text-slate-900">{inr(s.amountRupees * 100)}</p>
              <input
                type="range"
                min={1000}
                max={15000}
                step={500}
                value={s.amountRupees}
                onChange={(e) => s.setAmountRupees(Number(e.target.value))}
                className="mt-5 w-full cursor-pointer"
                aria-label="Loan amount in rupees"
              />
              <div className="mt-1 flex justify-between text-xs text-slate-500">
                <span>₹1,000</span>
                <span>₹15,000</span>
              </div>

              <div className="mt-4 flex flex-wrap justify-center gap-2">
                {QUICK_AMOUNTS.map((amt) => (
                  <button
                    key={amt}
                    type="button"
                    onClick={() => s.setAmountRupees(amt)}
                    className={`rounded-full px-3 py-1 text-xs font-semibold transition ${
                      s.amountRupees === amt
                        ? "bg-emerald-600 text-white"
                        : "bg-white text-slate-600 ring-1 ring-slate-200 hover:text-slate-900"
                    }`}
                  >
                    {inr(amt * 100)}
                  </button>
                ))}
              </div>
            </div>

            <h3 className="mt-6 text-sm font-semibold text-slate-800">Choose your daily AutoPay tenure</h3>
            <div className="mt-2.5 grid grid-cols-3 gap-3">
              {TENURES.map((t) => {
                const estDaily = estimateDailyRupees(s.amountRupees, t);
                const selected = s.tenure === t;
                return (
                  <button
                    key={t}
                    type="button"
                    onClick={() => s.setTenure(t)}
                    className={`rounded-2xl border p-4 text-center transition ${
                      selected
                        ? "border-emerald-500 bg-emerald-50 text-emerald-900 ring-2 ring-emerald-500/20"
                        : "border-slate-200 bg-white hover:border-slate-300"
                    }`}
                  >
                    <span className="block text-xl font-bold">{t} Days</span>
                    <span className={`mt-1 block text-xs font-medium ${selected ? "text-emerald-700" : "text-slate-500"}`}>
                      ~₹{estDaily.toLocaleString("en-IN")}/day
                    </span>
                  </button>
                );
              })}
            </div>

            <Button
              className="mt-6 w-full py-3 text-base"
              loading={busy === "underwrite"}
              disabled={!s.apiOnline || !hasSelection}
              onClick={() => void runUnderwrite()}
            >
              {busy === "underwrite" ? "Checking your eligibility…" : "Check My Eligibility"}
            </Button>
          </Card>
        </div>
      )}

      {step === 3 && s.result && !s.loan && (
        <div className="mx-auto max-w-2xl">
          <Card className="mt-4">
            <BackLink onClick={() => setStep(2)} label="Adjust amount or daily plan" />
            <div
              className={`mt-4 rounded-2xl p-5 ${
                s.result.approved ? "bg-emerald-50 ring-1 ring-emerald-200" : "bg-rose-50 ring-1 ring-rose-200"
              }`}
            >
              <div className="flex items-center gap-2.5">
                {s.result.approved ? (
                  <CheckCircle2 className="h-6 w-6 shrink-0 text-emerald-600" />
                ) : (
                  <XCircle className="h-6 w-6 shrink-0 text-rose-600" />
                )}
                <h2 className={`text-lg font-bold ${s.result.approved ? "text-emerald-900" : "text-rose-900"}`}>
                  {s.result.approved ? "You're Approved!" : "We Couldn't Approve This Amount Today"}
                </h2>
              </div>
              <p className="mt-3 text-sm leading-relaxed text-slate-700">
                {s.result.explanation.replace(/INR /g, "₹")}
              </p>
            </div>

            <div className="mt-4 grid grid-cols-3 gap-3 text-center">
              <Stat label="Requested Amount" value={inr(s.result.requested_amount_paise)} />
              <Stat label="Daily AutoPay" value={`${inr(s.result.daily_installment_paise)}/day`} />
              <Stat label="Max Eligible Limit" value={inr(s.result.max_limit_paise)} />
            </div>
            <p className="mt-2.5 text-center text-xs text-slate-500">
              {s.result.tenure_days}-day repayment plan · {s.result.apr_bps / 100}% annual reducing-balance interest
            </p>

            {s.result.approved ? (
              <Button
                className="mt-5 w-full py-3 text-base"
                loading={busy === "disburse"}
                disabled={!s.apiOnline}
                onClick={() => void acceptOffer()}
              >
                {busy === "disburse"
                  ? "Sending funds to your account…"
                  : `Accept & Receive ${inr(s.result.requested_amount_paise)}`}
              </Button>
            ) : (
              <div className="mt-5 flex flex-col gap-2.5 sm:flex-row">
                {s.result.max_limit_paise >= 1000_00 && (
                  <Button
                    className="flex-1"
                    loading={busy === "underwrite"}
                    onClick={() => void runUnderwrite(Math.floor(s.result!.max_limit_paise / 100))}
                  >
                    Check Eligible {inr(s.result.max_limit_paise)} Offer
                  </Button>
                )}
                <Button variant="secondary" className="flex-1" onClick={startOver}>
                  Choose Another Profile
                </Button>
              </div>
            )}
          </Card>
        </div>
      )}

      {step === 3 && s.loan && (
        <div className="mx-auto max-w-2xl">
          <Tracker s={s} busy={busy} feedback={feedback} onCollect={collect} onStartOver={startOver} />
        </div>
      )}
    </div>
  );
}

function Tracker({
  s,
  busy,
  feedback,
  onCollect,
  onStartOver,
}: {
  s: SharedState;
  busy: string | null;
  feedback: Feedback;
  onCollect: (k: "pay" | "miss" | "ff") => void;
  onStartOver: () => void;
}) {
  const loan = s.loan!;
  const schedule = loan.repayment_schedule;
  const total = schedule.reduce((sum, r) => sum + r.total_due_paise, 0);
  const repaid = schedule.filter((r) => r.status === "PAID").reduce((sum, r) => sum + r.total_due_paise, 0);
  const remaining = Math.max(total - repaid, 0);
  const paidDays = schedule.filter((r) => r.status === "PAID").length;
  const progress = total > 0 ? Math.min(100, Math.round((repaid / total) * 100)) : 0;
  const closed = loan.loan.status === "CLOSED";

  const firstOpen = schedule.findIndex((r) => r.status !== "PAID");
  const windowStart = Math.max(0, (firstOpen === -1 ? schedule.length - 6 : firstOpen - 2));
  const visible = schedule.slice(windowStart, windowStart + 7);

  return (
    <Card className="mt-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-lg font-bold text-slate-900">Loan Repayment Tracker</h2>
          <p className="text-xs text-slate-500">Principal received: {inr(loan.loan.principal_paise)}</p>
        </div>
        <Badge status={loan.loan.status} />
      </div>

      <div className="mt-5 rounded-2xl bg-slate-50 p-4">
        <div className="flex items-end justify-between">
          <p className="text-sm text-slate-600">
            <span className="text-2xl font-bold text-slate-900">{inr(repaid)}</span> repaid of {inr(total)}
          </p>
          <p className="text-sm font-bold text-emerald-700">{progress}%</p>
        </div>
        <div className="mt-2.5 h-3 overflow-hidden rounded-full bg-slate-200">
          <div
            className="h-full rounded-full bg-emerald-500 transition-all duration-500"
            style={{ width: `${progress}%` }}
          />
        </div>
        <div className="mt-4 grid grid-cols-3 gap-3 text-center">
          <Stat label="Remaining Balance" value={inr(remaining)} white />
          <Stat label="Daily AutoPay" value={`${inr(loan.loan.daily_debit_paise)}/day`} white />
          <Stat label="Days Completed" value={`${paidDays} of ${schedule.length}`} white />
        </div>
      </div>

      {feedback && (
        <div className="mt-4">
          <Notice tone={feedback.tone}>{feedback.text}</Notice>
        </div>
      )}

      {closed ? (
        <Button variant="secondary" className="mt-5 w-full" onClick={onStartOver}>
          Start a New Advance Application
        </Button>
      ) : (
        <div className="mt-5 grid gap-2.5 sm:grid-cols-3">
          <Button loading={busy === "pay"} disabled={!!busy} onClick={() => onCollect("pay")}>
            <Wallet className="h-4 w-4" />
            Pay Today&apos;s AutoPay
          </Button>
          <Button variant="danger" loading={busy === "miss"} disabled={!!busy} onClick={() => onCollect("miss")}>
            <XCircle className="h-4 w-4" />
            Simulate Missed Payment
          </Button>
          <Button variant="secondary" loading={busy === "ff"} disabled={!!busy} onClick={() => onCollect("ff")}>
            <FastForward className="h-4 w-4" />
            Fast-Forward 7 Days
          </Button>
        </div>
      )}

      <div className="mt-6 flex items-center justify-between">
        <h3 className="text-sm font-semibold text-slate-700">Upcoming &amp; Recent Daily AutoPays</h3>
        <button
          type="button"
          onClick={onStartOver}
          className="text-xs font-medium text-slate-500 hover:text-slate-800"
        >
          New Simulation
        </button>
      </div>
      <ul className="mt-2 divide-y divide-slate-100 rounded-xl border border-slate-200">
        {visible.map((r) => (
          <li key={r.id} className="flex items-center justify-between px-4 py-2.5 text-sm">
            <span className="text-slate-600">
              Day {r.day_number} ·{" "}
              {new Date(r.due_date).toLocaleDateString("en-IN", { day: "numeric", month: "short" })}
              {r.retry_count > 0 && (
                <span className="ml-2 text-xs text-amber-700">({r.retry_count} missed attempt{r.retry_count > 1 ? "s" : ""})</span>
              )}
            </span>
            <span className="flex items-center gap-3">
              <span className="font-semibold text-slate-900">{inr(r.total_due_paise)}</span>
              <Badge status={r.status} />
            </span>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function Stepper({
  step,
  canStep2,
  canStep3,
  onNavigate,
}: {
  step: 1 | 2 | 3;
  canStep2: boolean;
  canStep3: boolean;
  onNavigate: (target: 1 | 2 | 3) => void;
}) {
  const items: Array<{ n: 1 | 2 | 3; label: string; enabled: boolean }> = [
    { n: 1, label: "Choose Profile", enabled: true },
    { n: 2, label: "Amount & Plan", enabled: canStep2 },
    { n: 3, label: "Offer & AutoPay", enabled: canStep3 },
  ];
  return (
    <ol className="flex items-center gap-2">
      {items.map(({ n, label, enabled }) => {
        const done = step > n;
        const active = step === n;
        return (
          <li key={label} className="flex flex-1 items-center gap-2">
            <button
              type="button"
              disabled={!enabled}
              onClick={() => enabled && onNavigate(n)}
              className="inline-flex items-center gap-2 disabled:cursor-default"
            >
              <span
                className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-xs font-bold transition ${
                  done
                    ? "bg-emerald-600 text-white"
                    : active
                      ? "bg-slate-900 text-white"
                      : "bg-slate-200 text-slate-500"
                }`}
              >
                {done ? "✓" : n}
              </span>
              <span
                className={`hidden text-xs font-semibold sm:block ${
                  active ? "text-slate-900" : enabled ? "text-slate-600 hover:text-slate-900" : "text-slate-400"
                }`}
              >
                {label}
              </span>
            </button>
            {n < 3 && <span className="h-px flex-1 bg-slate-200" />}
          </li>
        );
      })}
    </ol>
  );
}

function Stat({ label, value, white = false }: { label: string; value: string; white?: boolean }) {
  return (
    <div className={`rounded-xl px-3 py-3 ${white ? "bg-white ring-1 ring-slate-200/70" : "bg-slate-50"}`}>
      <p className="text-xs text-slate-500">{label}</p>
      <p className="mt-0.5 font-bold text-slate-900">{value}</p>
    </div>
  );
}

function BackLink({ onClick, label }: { onClick: () => void; label: string }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="inline-flex items-center gap-1 text-xs font-medium text-slate-500 hover:text-slate-800"
    >
      <ArrowLeft className="h-3.5 w-3.5" /> {label}
    </button>
  );
}
