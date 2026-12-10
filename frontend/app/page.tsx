"use client";

import { useCallback, useEffect, useState } from "react";
import { ShieldCheck, Smartphone, WifiOff } from "lucide-react";
import BorrowerMode from "@/components/BorrowerMode";
import RiskOpsMode from "@/components/RiskOpsMode";
import { API_URL, api, type LoanDetail, type Sample, type Tenure, type UnderwriteResult } from "@/lib/api";

type Mode = "borrower" | "riskops";
type ApiState = "checking" | "online" | "offline";

export interface SharedState {
  samples: Sample[];
  selectedSample: string | null;
  setSelectedSample: (s: string | null) => void;
  uploadedFile: File | null;
  setUploadedFile: (f: File | null) => void;
  amountRupees: number;
  setAmountRupees: (n: number) => void;
  tenure: Tenure;
  setTenure: (t: Tenure) => void;
  result: UnderwriteResult | null;
  setResult: (r: UnderwriteResult | null) => void;
  loan: LoanDetail | null;
  setLoan: (l: LoanDetail | null) => void;
  apiOnline: boolean;
}

export default function Home() {
  const [mode, setMode] = useState<Mode>("borrower");
  const [apiState, setApiState] = useState<ApiState>("checking");
  const [samples, setSamples] = useState<Sample[]>([]);
  const [selectedSample, setSelectedSample] = useState<string | null>(null);
  const [uploadedFile, setUploadedFile] = useState<File | null>(null);
  const [amountRupees, setAmountRupees] = useState(3500);
  const [tenure, setTenure] = useState<Tenure>(90);
  const [result, setResult] = useState<UnderwriteResult | null>(null);
  const [loan, setLoan] = useState<LoanDetail | null>(null);

  const checkHealth = useCallback(async () => {
    try {
      await api.health();
      setApiState("online");
      if (samples.length === 0) setSamples(await api.samples());
    } catch {
      setApiState("offline");
    }
  }, [samples.length]);

  useEffect(() => {
    void checkHealth();
    const id = setInterval(() => void checkHealth(), 15000);
    return () => clearInterval(id);
  }, [checkHealth]);

  const shared: SharedState = {
    samples,
    selectedSample,
    setSelectedSample,
    uploadedFile,
    setUploadedFile,
    amountRupees,
    setAmountRupees,
    tenure,
    setTenure,
    result,
    setResult,
    loan,
    setLoan,
    apiOnline: apiState === "online",
  };

  const dot = { checking: "bg-slate-300", online: "bg-emerald-500", offline: "bg-rose-500" }[apiState];
  const dotLabel = { checking: "Connecting…", online: "API Connected", offline: "API Offline" }[apiState];

  return (
    <main className="mx-auto max-w-6xl px-4 pb-16 pt-6 sm:px-6">
      <header className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-emerald-600 text-lg font-bold text-white">O</div>
          <div>
            <h1 className="text-lg font-bold text-slate-900">Okredit</h1>
            <p className="text-xs text-slate-500">Fair daily credit for gig workers</p>
          </div>
        </div>

        <div className="flex items-center gap-4">
          <div className="inline-flex rounded-full border border-slate-200 bg-white p-1 shadow-sm">
            {(
              [
                { key: "borrower", label: "Borrower Mode", Icon: Smartphone },
                { key: "riskops", label: "Risk Ops Mode", Icon: ShieldCheck },
              ] as const
            ).map(({ key, label, Icon }) => (
              <button
                key={key}
                onClick={() => setMode(key)}
                className={`inline-flex items-center gap-1.5 rounded-full px-4 py-1.5 text-sm font-semibold transition ${
                  mode === key ? "bg-slate-900 text-white" : "text-slate-600 hover:text-slate-900"
                }`}
              >
                <Icon className="h-4 w-4" />
                {label}
              </button>
            ))}
          </div>
          <span className="inline-flex items-center gap-2 text-xs font-medium text-slate-600">
            <span className={`h-2.5 w-2.5 rounded-full ${dot} ${apiState === "online" ? "animate-pulse" : ""}`} />
            {dotLabel}
          </span>
        </div>
      </header>

      {apiState === "offline" && (
        <div className="mt-5 flex items-start gap-3 rounded-2xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800">
          <WifiOff className="mt-0.5 h-5 w-5 shrink-0" />
          <div>
            <p className="font-semibold">We can&apos;t reach the Okredit server right now.</p>
            <p className="mt-0.5 text-rose-700">
              Start the backend at <code className="rounded bg-white px-1">{API_URL}</code> and this page will reconnect automatically.
            </p>
          </div>
        </div>
      )}

      <section className="mt-6">{mode === "borrower" ? <BorrowerMode {...shared} /> : <RiskOpsMode {...shared} />}</section>
    </main>
  );
}
