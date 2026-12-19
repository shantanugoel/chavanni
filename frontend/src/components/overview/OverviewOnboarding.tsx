import { ArrowUpRight, Plus, RefreshCw, Upload } from "lucide-react";
import React from "react";
import type { components } from "../../api/schema";
import type { OverviewNavigate } from "../../lib/overview";

type OverviewResponse = components["schemas"]["OverviewResponse"];

export const OverviewOnboarding: React.FC<{
  data: OverviewResponse;
  syncing: boolean;
  onNavigate: OverviewNavigate;
  onOpenManual: () => void;
  onSyncAll: () => void;
}> = ({ data, syncing, onNavigate, onOpenManual, onSyncAll }) => (
      <div className="space-y-6 max-w-4xl">
        <div className="cv-card p-6 sm:p-8 space-y-3">
          <div className="inline-flex items-center px-2.5 py-0.5 rounded-full bg-[var(--cv-accent-soft)] text-[var(--cv-accent)] text-[11px] font-semibold uppercase tracking-wider">
            {data.scope_label} · Getting Started
          </div>
          <h1 className="font-serif-display text-[28px] sm:text-[32px] leading-tight text-[var(--cv-ink)]">
            Welcome to your Chavanni Ledger
          </h1>
          <p className="text-[14px] text-[var(--cv-ink-muted)] max-w-2xl leading-relaxed">
            Your SQLite ledger is initialized and private. Import a CAMS/KFintech CAS PDF or
            Zerodha tradebook, add your first asset manually, or sync free AMFI &amp; NSE feeds to
            begin tracking returns and taxes.
          </p>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          <button
            type="button"
            onClick={() => onNavigate("inbox")}
            className="cv-card p-5 text-left hover:border-[var(--cv-accent)] group space-y-2.5"
          >
            <div className="w-9 h-9 rounded-[8px] bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] flex items-center justify-center">
              <Upload className="w-4 h-4" />
            </div>
            <div className="text-[15px] font-semibold flex items-center justify-between">
              <span>1. Import statements</span>
              <ArrowUpRight className="w-4 h-4 text-[var(--cv-ink-muted)] group-hover:text-[var(--cv-accent)]" />
            </div>
            <p className="text-[12px] text-[var(--cv-ink-muted)] leading-relaxed">
              Drop CAMS/KFintech CAS PDFs, NSDL/CDSL Demat CAS, Zerodha CSV/XLSX, or CDSL Easi
              files with automatic deduplication.
            </p>
          </button>

          <button
            type="button"
            onClick={onOpenManual}
            className="cv-card p-5 text-left hover:border-[var(--cv-accent)] group space-y-2.5"
          >
            <div className="w-9 h-9 rounded-[8px] bg-[var(--cv-accent-soft)] text-[var(--cv-accent)] flex items-center justify-center">
              <Plus className="w-4 h-4" />
            </div>
            <div className="text-[15px] font-semibold flex items-center justify-between">
              <span>2. Add holding manually</span>
              <ArrowUpRight className="w-4 h-4 text-[var(--cv-ink-muted)] group-hover:text-[var(--cv-accent)]" />
            </div>
            <p className="text-[12px] text-[var(--cv-ink-muted)] leading-relaxed">
              Record Indian stocks, mutual funds, SGBs, EPF, or PPF with live NSE &amp; AMFI
              autocomplete.
            </p>
          </button>

          <button
            type="button"
            disabled={syncing}
            onClick={onSyncAll}
            className="cv-card p-5 text-left hover:border-[var(--cv-accent)] group space-y-2.5 disabled:opacity-60"
          >
            <div className="w-9 h-9 rounded-[8px] bg-[var(--cv-gold-soft)] text-[var(--cv-gold)] flex items-center justify-center">
              <RefreshCw className={`w-4 h-4 ${syncing ? "animate-spin" : ""}`} />
            </div>
            <div className="text-[15px] font-semibold flex items-center justify-between">
              <span>{syncing ? "Syncing feeds…" : "3. Sync free feeds"}</span>
              <ArrowUpRight className="w-4 h-4 text-[var(--cv-ink-muted)] group-hover:text-[var(--cv-accent)]" />
            </div>
            <p className="text-[12px] text-[var(--cv-ink-muted)] leading-relaxed">
              Fetch daily AMFI NAVs, NSE UDiFF Bhavcopy closes, and Nifty 50 TRI benchmark data at
              zero cost.
            </p>
          </button>
        </div>
      </div>
  );
