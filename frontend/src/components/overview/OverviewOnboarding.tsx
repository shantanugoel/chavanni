import { ArrowUpRight, Database, FileText, Plus, Upload } from "lucide-react";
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
  onEnterSample: () => Promise<void> | void;
}> = ({ data, onNavigate, onOpenManual, onEnterSample }) => (
  <div className="space-y-6 max-w-5xl">
    <div className="cv-card p-6 sm:p-8 space-y-3">
      <div className="inline-flex items-center px-2.5 py-0.5 rounded-full bg-[var(--cv-accent-soft)] text-[var(--cv-accent)] text-[11px] font-semibold uppercase tracking-wider">
        {data.scope_label} · Getting Started
      </div>
      <h1 className="font-serif-display text-[28px] sm:text-[32px] leading-tight text-[var(--cv-ink)]">
        Start with your statements, or explore sample data
      </h1>
      <p className="text-[14px] text-[var(--cv-ink-muted)] max-w-3xl leading-relaxed">
        Your ledger is private and lives on this computer. Choose one of the two starting points
        below: import a statement from your mutual funds or broker, or explore the workbench with
        made-up sample data first.
      </p>
    </div>

    <div className="grid grid-cols-1 lg:grid-cols-[1.35fr_1fr] gap-4 items-start">
      <section className="cv-card p-5 sm:p-6 space-y-4">
        <div className="flex items-start gap-3">
          <div className="w-9 h-9 rounded-[8px] bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] flex items-center justify-center shrink-0">
            <Upload className="w-4 h-4" />
          </div>
          <div className="space-y-1">
            <div className="inline-flex items-center px-2 py-0.5 rounded-full bg-[var(--cv-accent-soft)] text-[var(--cv-accent)] text-[10.5px] font-semibold uppercase tracking-wider">
              Recommended first step
            </div>
            <h2 className="text-[17px] font-semibold text-[var(--cv-ink)]">
              1. Import your detailed CAMS / KFintech CAS
            </h2>
            <p className="text-[12.5px] text-[var(--cv-ink-muted)] leading-relaxed">
              The detailed Consolidated Account Statement (CAS) lists every purchase, sale, switch
              and SIP across your mutual fund folios, with dates and prices. A summary CAS shows only
              today&apos;s holdings and values, so it is not enough to work out returns, cost or
              capital gains.
            </p>
          </div>
        </div>

        <ol className="space-y-2.5 text-[12.5px] text-[var(--cv-ink)] leading-relaxed pl-4 list-decimal marker:text-[var(--cv-accent)] marker:font-semibold">
          <li>
            Go to the official CAMS website{" "}
            <a
              href="https://www.camsonline.com/Investors/Statements/Consolidated-Account-Statement"
              target="_blank"
              rel="noreferrer"
              className="text-[var(--cv-accent)] underline"
            >
              camsonline.com
            </a>{" "}
            (Statements → CAS - CAMS+KFintech), the{" "}
            <a
              href="https://mfs.kfintech.com/investor/General/ConsolidatedAccountStatement"
              target="_blank"
              rel="noreferrer"
              className="text-[var(--cv-accent)] underline"
            >
              KFintech CAS page
            </a>
            , or{" "}
            <a
              href="https://www.mfcentral.com"
              target="_blank"
              rel="noreferrer"
              className="text-[var(--cv-accent)] underline"
            >
              MFCentral
            </a>
            , the joint CAMS and KFintech portal.
          </li>
          <li>
            Choose statement type <strong>Detailed</strong> — not <strong>Summary</strong> — and
            include zero-balance folios too.
          </li>
          <li>
            Ask for all folios from the earliest date you invested until today: on CAMS enter
            01/01/1990 as the start date. On MFCentral one request covers up to 365 days, so
            download one Detailed CAS for each year you need.
          </li>
          <li>
            The PDF is emailed to the address registered in your folios, protected with the
            password you set. Upload it in Inbox → Import statement; enter the password there or
            save it first in Settings → Security &amp; Secrets.
          </li>
        </ol>

        <div className="flex flex-wrap items-center gap-2 pt-1">
          <button
            type="button"
            onClick={() => onNavigate("inbox")}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-[6px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] text-[13px] font-semibold transition-colors"
          >
            <FileText className="w-3.5 h-3.5" />
            <span>Import statements</span>
            <ArrowUpRight className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={onOpenManual}
            className="inline-flex items-center gap-1.5 px-3 py-2 rounded-[6px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] text-[12.5px] hover:border-[var(--cv-accent)]"
          >
            <Plus className="w-3.5 h-3.5" />
            <span>Add a holding manually</span>
          </button>
        </div>
        <p className="text-[11.5px] text-[var(--cv-ink-muted)] leading-relaxed">
          You can also import NSDL/CDSL demat statements, a Zerodha tradebook (CSV or XLSX), a CDSL
          Easi transaction file or a Chavanni CSV.
        </p>
      </section>

      <section className="cv-card p-5 sm:p-6 space-y-4">
        <div className="flex items-start gap-3">
          <div className="w-9 h-9 rounded-[8px] bg-[var(--cv-gold-soft)] text-[var(--cv-gold)] flex items-center justify-center shrink-0">
            <Database className="w-4 h-4" />
          </div>
          <div className="space-y-1">
            <h2 className="text-[17px] font-semibold text-[var(--cv-ink)]">
              2. Explore with sample data
            </h2>
            <p className="text-[12.5px] text-[var(--cv-ink-muted)] leading-relaxed">
              Open a complete made-up family portfolio to see every page with numbers in place.
              Sample data is kept in its own separate database beside your real one: nothing you do
              in sample mode changes your real ledger, imports or backups, and it never downloads
              prices or runs feeds.
            </p>
          </div>
        </div>
        <ul className="text-[12px] text-[var(--cv-ink-muted)] space-y-1.5 leading-relaxed list-disc pl-4">
          <li>A permanent <strong>Sample data</strong> label is shown on every page while it is open.</li>
          <li>You can try imports, edits, exports and backups without touching real data.</li>
          <li>One click on <strong>Leave</strong> returns to your real ledger and deletes the sample database.</li>
        </ul>
        <button
          type="button"
          onClick={() => void onEnterSample()}
          className="w-full inline-flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-[6px] border border-[var(--cv-gold)] bg-[var(--cv-gold-soft)] text-[var(--cv-ink)] text-[13px] font-semibold hover:border-[var(--cv-accent)] transition-colors"
        >
          <Database className="w-3.5 h-3.5" />
          <span>Explore with sample data</span>
        </button>
      </section>
    </div>
  </div>
);
