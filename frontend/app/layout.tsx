import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Okredit · Cash-flow credit for gig workers",
  description: "Embedded cash-flow underwriting and daily micro-repayment ledger.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body className="min-h-screen bg-canvas font-sans antialiased">{children}</body>
    </html>
  );
}
