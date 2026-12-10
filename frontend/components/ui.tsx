import { Loader2 } from "lucide-react";
import { STATUS_BADGES, TONE_CLASSES } from "@/lib/format";

export function Spinner({ className = "h-4 w-4" }: { className?: string }) {
  return <Loader2 className={`${className} animate-spin`} aria-hidden />;
}

export function Badge({ status }: { status: string }) {
  const badge = STATUS_BADGES[status] ?? { label: status, tone: "slate" as const };
  return (
    <span className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold ring-1 ${TONE_CLASSES[badge.tone]}`}>
      {badge.label}
    </span>
  );
}

export function Card({ children, className = "" }: { children: React.ReactNode; className?: string }) {
  return <div className={`rounded-2xl border border-slate-200 bg-white p-5 shadow-sm ${className}`}>{children}</div>;
}

interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  loading?: boolean;
  variant?: "primary" | "secondary" | "danger";
}

export function Button({ loading, variant = "primary", children, className = "", disabled, ...rest }: ButtonProps) {
  const styles = {
    primary: "bg-emerald-600 text-white hover:bg-emerald-700 shadow-sm",
    secondary: "bg-white text-slate-700 border border-slate-300 hover:bg-slate-50",
    danger: "bg-white text-rose-700 border border-rose-200 hover:bg-rose-50",
  }[variant];
  return (
    <button
      {...rest}
      disabled={disabled || loading}
      className={`inline-flex items-center justify-center gap-2 rounded-xl px-4 py-2.5 text-sm font-semibold transition disabled:cursor-not-allowed disabled:opacity-60 ${styles} ${className}`}
    >
      {loading && <Spinner />}
      {children}
    </button>
  );
}

export function Notice({ tone, children }: { tone: "emerald" | "amber" | "rose" | "sky"; children: React.ReactNode }) {
  return <div className={`rounded-xl px-4 py-3 text-sm ring-1 ${TONE_CLASSES[tone]}`}>{children}</div>;
}
