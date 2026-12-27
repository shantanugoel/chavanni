import { BookOpen, ChevronDown, ChevronRight, Download, Upload, X } from "../ui/icons";
import React, { useEffect, useRef, useState } from "react";
import { ContributeRecipeModal } from "./ContributeRecipeModal";
import { InboxPreview } from "./InboxPreview";
import type { InboxImportState } from "../../hooks/useInboxImport";
import {
  fileId,
  type AccountDto,
  type ContributedFormatContext,
  type PanDto,
} from "../../lib/inbox";
import { maskPanText } from "../../lib/pan";
import { CDSL_CSV_SOURCE_KIND, CDSL_TILDE_SOURCE_KIND, STATEMENT_FILE_ACCEPT } from "../../lib/sourceLabels";
import { maskInrText } from "../../lib/privacy";
import { Button, Callout, Card, Field, IconButton, Input, Select } from "../ui";

export const InboxUploadTab: React.FC<{
  s: InboxImportState;
  pans: PanDto[];
  accounts: AccountDto[];
  privacy: boolean;
}> = ({ s, pans, accounts, privacy }) => {
  const { files, dragActive, setDragActive, fileInputRef, password, setPassword, sourceKind, setSourceKind, stepText, batchItems, commitResult, commitWarnings = [], manualCommits = [], dismissManualCommit, dismissAllManualCommits, previewing, previewSlow, committing, error, guideOpen, setGuideOpen, addFiles, removeFile, clearAllFiles, handlePreview, downloadCsvTemplate, currentStep } = s;
  const [contributingContext, setContributingContext] = useState<ContributedFormatContext | null>(
    null
  );
  const commitResultRef = useRef<HTMLDivElement | null>(null);
  const announcedResultRef = useRef<string | null>(null);
  useEffect(() => {
    // Coming back from another page shows the same result again; don't move focus to it twice.
    if (commitResult && commitResult !== announcedResultRef.current) {
      commitResultRef.current?.focus();
    }
    announcedResultRef.current = commitResult;
  }, [commitResult]);
  return (
    <div className="space-y-4">
          {/* 3-Step Import Progress Header */}
          <Card className="px-4 py-2.5 flex flex-wrap items-center gap-3 text-sm">
            {(
              [
                [1, "Select files"],
                [2, "Review changes & account owners"],
                [3, "Add to ledger"],
              ] as const
            ).map(([stepNum, label], idx) => {
              const active = currentStep === stepNum;
              const done = currentStep > stepNum;
              return (
                <React.Fragment key={stepNum}>
                  {idx > 0 && <span aria-hidden="true" className="text-ink-muted">→</span>}
                  <div
                    className={`inline-flex items-center gap-1.5 ${
                      active
                        ? "font-semibold text-accent"
                        : done
                        ? "text-gain font-semibold"
                        : "text-ink-muted"
                    }`}
                  >
                    <span
                      className={`w-5 h-5 rounded-full inline-flex items-center justify-center text-xs font-semibold ${
                        active
                          ? "bg-accent text-accent-ink"
                          : done
                          ? "bg-gain-soft text-gain border border-gain/40"
                          : "bg-surface-sunken text-ink-muted"
                      }`}
                    >
                      {done ? "✓" : stepNum}
                    </span>
                    <span>{label}</span>
                  </div>
                </React.Fragment>
              );
            })}
          </Card>

          <Card as="form" onSubmit={handlePreview} className="p-5 space-y-4">
            <div className="text-base text-ink-muted leading-relaxed">
              Drop one or more statements. Preview shows{" "}
              <span className="font-semibold text-gain">+ New</span>,{" "}
              <span className="font-semibold text-accent">≈ Settles broker trades</span>,{" "}
              <span className="font-semibold text-warning">? Needs answer</span>,{" "}
              <span className="font-semibold">= Duplicate</span>, and{" "}
              <span className="font-semibold text-warning">! Conflict</span> before
              writing anything to your ledger.
            </div>

            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept={STATEMENT_FILE_ACCEPT}
              disabled={committing}
              onChange={(e) => {
                if (e.target.files?.length) addFiles(e.target.files);
                e.target.value = "";
              }}
              className="sr-only"
              tabIndex={-1}
              aria-hidden="true"
            />
            <button
              type="button"
              disabled={committing}
              onDragOver={(e) => {
                e.preventDefault();
                setDragActive(true);
              }}
              onDragLeave={() => setDragActive(false)}
              onDrop={(e) => {
                e.preventDefault();
                setDragActive(false);
                if (e.dataTransfer.files?.length) {
                  addFiles(e.dataTransfer.files);
                }
              }}
              onClick={() => fileInputRef.current?.click()}
              className={`w-full p-6 rounded-box border border-dashed cursor-pointer text-center motion-colors ${
                dragActive
                  ? "border-accent bg-accent-soft"
                  : "border-rule-strong bg-surface hover:border-accent"
              }`}
            >
              <Upload className="w-5 h-5 mx-auto mb-2 text-accent" aria-hidden="true" />
              {files.length > 0 ? (
                <span className="block text-base">
                  <span className="font-semibold text-ink">
                    {files.length} file{files.length === 1 ? "" : "s"} queued
                  </span>{" "}
                  <span className="text-ink-muted">— click or drop to add more</span>
                </span>
              ) : (
                <span className="block text-base text-ink-muted space-y-1">
                  <span className="block font-semibold text-accent">
                    Drop statement files here or click to browse (single or multiple)
                  </span>
                  <span className="block text-xs">
                    Supports: CAMS / KFintech / MFCentral MF CAS PDF · NSDL / CDSL Demat CAS PDF · Zerodha
                    Console CSV / XLSX · E*TRADE Stock Plan XLSX · Charles Schwab CSV · Groww, Kotak Neo,
                    Kuvera and Upstox CSV · CDSL Easi transaction file or CSV · Chavanni CSV · any other CSV or Excel file,
                    by matching its columns
                  </span>
                </span>
              )}
            </button>

            {files.length > 0 && (
              <div className="border border-rule rounded-box bg-surface p-2.5 space-y-2">
                <div className="flex items-center justify-between text-xs text-ink-muted px-1">
                  <span>Queued files ({files.length}, sorted by filename)</span>
                  <Button variant="danger-quiet" size="sm" disabled={committing} onClick={clearAllFiles}>
                    Clear all
                  </Button>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {files.map((f) => {
                    const id = fileId(f);
                    return (
                      <span
                        key={id}
                        className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-box border border-rule bg-surface-raised text-sm"
                      >
                        <span className="font-semibold max-w-56 truncate">{maskPanText(f.name)}</span>
                        <span className="text-xs text-ink-muted">
                          ({(f.size / 1024).toFixed(1)} KB)
                        </span>
                        <IconButton
                          size="sm"
                          disabled={committing}
                          label={`Remove ${maskPanText(f.name)}`}
                          onClick={() => removeFile(id)}
                        >
                          <X />
                        </IconButton>
                      </span>
                    );
                  })}
                </div>
              </div>
            )}

            <div className="grid grid-cols-1 md:grid-cols-2 gap-3 items-end">
              <Field label="CAS PDF password (if any)">
                <Input
                  type="password"
                  value={password}
                  disabled={committing}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Leave blank to try saved CAS passwords from Settings"
                />
              </Field>

              <Field label="Format override">
                <Select
                  label="Format override"
                  value={sourceKind}
                  disabled={committing}
                  onValueChange={setSourceKind}
                  options={[
                    { value: "", label: "Auto-detect" },
                    { value: "cas", label: "CAS PDF (CAMS / KFintech / MFCentral / NSDL / CDSL)" },
                    { value: "zerodha_tradebook", label: "Zerodha Tradebook CSV" },
                    { value: "zerodha_xlsx", label: "Zerodha Tradebook XLSX" },
                    { value: CDSL_TILDE_SOURCE_KIND, label: "CDSL Easi transaction file (tilde-delimited)" },
                    { value: CDSL_CSV_SOURCE_KIND, label: "CDSL Easi Transaction-cum-Holding CSV" },
                    { value: "etrade_benefit_history", label: "E*TRADE Stock Plan Benefit History (XLSX)" },
                    { value: "etrade_gl", label: "E*TRADE Stock Plan Gains & Losses Expanded (XLSX)" },
                    { value: "etrade_cash_transactions", label: "E*TRADE Stock Plan Cash Transactions (XLSX)" },
                    { value: "schwab_awards_transactions", label: "Schwab Equity Awards transactions (CSV)" },
                    { value: "schwab_brokerage", label: "Schwab brokerage history (CSV)" },
                    { value: "chavanni_csv", label: "Chavanni Universal CSV" },
                  ]}
                />
              </Field>
            </div>

            <div className="flex flex-wrap items-center gap-3">
              <Button
                type="submit"
                variant={files.length > 0 && batchItems.length === 0 ? "primary" : "secondary"}
                icon={<Upload />}
                disabled={files.length === 0 || previewing || committing}
              >
                {previewing
                  ? "Previewing…"
                  : files.length > 1
                  ? `Preview ${files.length} files`
                  : "Preview diff"}
              </Button>
              <Button variant="secondary" icon={<Download />} onClick={downloadCsvTemplate}>
                Download CSV template
              </Button>
              {stepText && (
                <span className="min-w-0 text-sm text-ink-muted wrap-anywhere">
                  {stepText}
                  {previewing && previewSlow
                    ? " Still reading, or waiting for another file to finish…"
                    : ""}
                </span>
              )}
            </div>
          </Card>

          {/* Collapsible Statement Export Guide */}
          <Card className="overflow-hidden">
            <button
              type="button"
              onClick={() => setGuideOpen((v) => !v)}
              className="w-full px-4 py-3 flex items-center justify-between gap-2 text-left hover:bg-surface-hover motion-colors"
            >
              <span className="inline-flex items-center gap-2 text-base font-semibold">
                <BookOpen className="w-4 h-4 text-accent" />
                <span>How to export your statements</span>
              </span>
              {guideOpen ? (
                <ChevronDown className="w-4 h-4 text-ink-muted" />
              ) : (
                <ChevronRight className="w-4 h-4 text-ink-muted" />
              )}
            </button>
            {guideOpen && (
              <div className="px-4 pb-4 pt-2 border-t border-rule grid grid-cols-1 md:grid-cols-2 gap-3 text-sm">
                <div className="p-3 rounded-box bg-surface border border-rule space-y-1">
                  <div className="font-semibold text-ink">
                    CAMS / KFintech / MFCentral (Mutual Funds)
                  </div>
                  <p className="text-ink-muted leading-relaxed">
                    Request a <strong>Detailed CAS PDF</strong> (not Summary) covering your full
                    transaction history since inception (MFCentral supports Detailed CAS from
                    1 Jan 2023+): a Summary CAS has no dates or prices, so returns and tax cannot
                    be worked out from it. Save your PDF password in Settings → Security &amp;
                    Secrets for automatic unlocking.
                  </p>
                </div>
                <div className="p-3 rounded-box bg-surface border border-rule space-y-1">
                  <div className="font-semibold text-ink">
                    Zerodha Console (Stocks &amp; ETFs)
                  </div>
                  <p className="text-ink-muted leading-relaxed">
                    Go to <strong>Console → Reports → Tradebook</strong>, select Segment: Equity,
                    and export XLSX or CSV. You can drop multiple financial-year files at once —
                    Chavanni sorts and deduplicates automatically.
                  </p>
                </div>
                <div className="p-3 rounded-box bg-surface border border-rule space-y-1">
                  <div className="font-semibold text-ink">
                    Groww, Kuvera &amp; Upstox
                  </div>
                  <p className="text-ink-muted leading-relaxed">
                    Download the CSV: <strong>Groww → Reports → Stocks → Order History</strong>,{" "}
                    <strong>Kuvera → Reports → Transactions</strong> (mutual funds), or{" "}
                    <strong>Upstox → Reports → Tradebook → Equity</strong>.
                  </p>
                </div>
                <div className="p-3 rounded-box bg-surface border border-rule space-y-1">
                  <div className="font-semibold text-ink">
                    Any Other Broker
                  </div>
                  <p className="text-ink-muted leading-relaxed">
                    Choose the broker&apos;s CSV or Excel list of trades above. If Chavanni doesn&apos;t
                    know it, you say once what each column means, and later files with the same
                    columns are read on their own.
                  </p>
                </div>
                <div className="p-3 rounded-box bg-surface border border-rule space-y-1">
                  <div className="font-semibold text-ink">
                    NSDL / CDSL Demat CAS &amp; CDSL Easi
                  </div>
                  <p className="text-ink-muted leading-relaxed">
                    Drop your monthly NSDL/CDSL consolidated demat CAS PDF or CDSL Easi{" "}
                    transaction file or Transaction-cum-Holding CSV to record closing balances for
                    statement reconciliation. Credits and debits that match your broker&apos;s
                    trades settle them instead of adding units; anything else is asked about before
                    adding the rows.
                  </p>
                </div>
                <div className="p-3 rounded-box bg-surface border border-rule space-y-1">
                  <div className="font-semibold text-ink">
                    E*TRADE Stock Plan (RSU, ESPP &amp; Dividends)
                  </div>
                  <p className="text-ink-muted leading-relaxed">
                    In <strong>E*TRADE → At Work → My Account</strong>, export Excel files:{" "}
                    <strong>Benefit History → Download Expanded</strong> (<code>BenefitHistory.xlsx</code>{" "}
                    for vests &amp; ESPP purchases), <strong>Gains &amp; Losses → Download Expanded</strong>{" "}
                    (<code>G&amp;L_Expanded.xlsx</code> for sales, one per year), and{" "}
                    <strong>Transactions / Cash</strong> (<code>Cash_Transactions_*.xlsx</code> for
                    dividends). Drop them together in any order. Skip <code>ByBenefitType.xlsx</code>{" "}
                    and 90-day statement PDFs.
                  </p>
                </div>
                <div className="p-3 rounded-box bg-surface border border-rule space-y-1">
                  <div className="font-semibold text-ink">
                    Charles Schwab (Brokerage &amp; Equity Awards)
                  </div>
                  <p className="text-ink-muted leading-relaxed">
                    In <strong>Accounts → History</strong>, choose your brokerage account or{" "}
                    <strong>Equity Award Center</strong>, the longest date range and all transaction
                    types, then <strong>Search → Export → CSV</strong>. Drop both files in any order,
                    as downloaded. Trades and dividends are added. Vests, ESPP purchases, share
                    transfers and splits are listed for you to enter.
                  </p>
                </div>
                <div className="p-3 rounded-box bg-surface border border-rule space-y-1">
                  <div className="font-semibold text-ink">
                    EPF, PPF &amp; NPS
                  </div>
                  <p className="text-ink-muted leading-relaxed">
                    Use the <strong>Chavanni CSV template</strong> above for bulk imports
                    (including NPS scheme columns), or add contributions and interest payouts
                    directly from Holdings → Add transaction or the NPS panel.
                  </p>
                </div>
              </div>
            )}
          </Card>

          {error && <Callout tone="error" className="wrap-anywhere">{error}</Callout>}

          {commitResult && (
            <div ref={commitResultRef} role="status" tabIndex={-1} className="space-y-2">
              <Callout tone="success" className="wrap-anywhere">{commitResult}</Callout>
              {commitWarnings.length > 0 && (
                <Callout
                  tone="warning"
                  title={<>Import notices ({commitWarnings.length})</>}
                >
                  <ul className="list-disc pl-5 space-y-0.5 text-sm">
                    {commitWarnings.map((w, idx) => (
                      <li key={idx} className="wrap-anywhere">
                        {privacy ? maskInrText(w) : w}
                      </li>
                    ))}
                  </ul>
                </Callout>
              )}
            </div>
          )}

          {manualCommits.length > 0 && (
            <div
              role="region"
              aria-label="Contribute broker format"
              className="p-3 rounded-box border border-rule-strong bg-surface-raised text-sm space-y-2"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <span className="font-semibold text-ink">
                    Want others with this broker format to import it automatically?
                  </span>{" "}
                  <span className="text-ink-muted">
                    Generate a local <span className="font-mono-code">.toml</span> recipe and
                    made-up sample with zero personal data.
                  </span>
                </div>
                {manualCommits.length > 1 && dismissAllManualCommits && (
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={dismissAllManualCommits}
                  >
                    Dismiss all
                  </Button>
                )}
              </div>
              <div className="flex flex-wrap gap-2">
                {manualCommits.map((ctx) => (
                  <div
                    key={ctx.importFileId}
                    className="inline-flex flex-wrap items-center gap-2 px-2.5 py-1 rounded-box border border-rule bg-surface"
                  >
                    <span className="font-semibold text-ink max-w-[200px] truncate">
                      {maskPanText(ctx.fileName)}
                    </span>
                    <Button
                      variant="primary"
                      size="sm"
                      onClick={() => setContributingContext(ctx)}
                    >
                      Contribute this format
                    </Button>
                    {dismissManualCommit && (
                      <IconButton
                        size="sm"
                        label={`Dismiss contribute prompt for ${maskPanText(ctx.fileName)}`}
                        onClick={() => dismissManualCommit(ctx.importFileId)}
                      >
                        <X />
                      </IconButton>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          {contributingContext && (
            <ContributeRecipeModal
              context={contributingContext}
              onClose={() => setContributingContext(null)}
            />
          )}

      {batchItems.length > 0 && (
        <InboxPreview s={s} pans={pans} accounts={accounts} privacy={privacy} />
      )}
    </div>
  );
};
