import React, { useEffect, useRef } from "react";
import { InboxErrorBanner } from "./InboxErrorBanner";
import { InboxPreview } from "./InboxPreview";
import type { InboxImportState } from "../../hooks/useInboxImport";
import { fileId, type AccountDto, type PanDto } from "../../lib/inbox";
import { maskPanText } from "../../lib/pan";
import { CDSL_CSV_SOURCE_KIND, CDSL_TILDE_SOURCE_KIND, STATEMENT_FILE_ACCEPT } from "../../lib/sourceLabels";
import { Button } from "../ui/Button";
import { Input, Select } from "../ui/Field";
import { IconButton } from "../ui/IconButton";
import {
  BookIcon,
  CheckIcon,
  ChevronDownIcon,
  ChevronRightIcon,
  CloseIcon,
  DownloadIcon,
  UploadIcon,
} from "../ui/icons";

export const InboxUploadTab: React.FC<{
  s: InboxImportState;
  pans: PanDto[];
  accounts: AccountDto[];
  privacy: boolean;
}> = ({ s, pans, accounts, privacy }) => {
  const { files, dragActive, setDragActive, fileInputRef, password, setPassword, sourceKind, setSourceKind, stepText, batchItems, commitResult, previewing, previewSlow, committing, error, guideOpen, setGuideOpen, addFiles, removeFile, clearAllFiles, handlePreview, downloadCsvTemplate, currentStep } = s;
  const commitResultRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (commitResult) commitResultRef.current?.focus();
  }, [commitResult]);
  return (
    <div className="space-y-4">
          {/* 3-Step Import Progress Header */}
          <div className="cv-card px-4 py-2.5 flex flex-wrap items-center gap-3 text-xs">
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
                  {idx > 0 && <ChevronRightIcon className="size-3.5 text-ink-muted" />}
                  <div
                    className={`inline-flex items-center gap-1.5 ${
                      active
                        ? "font-medium text-accent"
                        : done
                        ? "font-medium text-gain"
                        : "text-ink-muted"
                    }`}
                  >
                    <span
                      className={`w-5 h-5 rounded-full inline-flex items-center justify-center text-2xs font-medium ${
                        active
                          ? "bg-accent text-accent-ink"
                          : done
                          ? "bg-gain-soft text-gain border border-gain/40"
                          : "bg-surface-sunken text-ink-muted"
                      }`}
                    >
                      {done ? <CheckIcon className="size-3" /> : stepNum}
                    </span>
                    <span>{label}</span>
                  </div>
                </React.Fragment>
              );
            })}
          </div>

          <form onSubmit={handlePreview} className="cv-card p-5 space-y-4">
            <div className="text-sm text-ink-muted leading-relaxed">
              Drop one or multiple statements (e.g. yearly Zerodha Console CSV/XLSX exports,
              CAMS/KFintech CAS PDFs, CDSL Easi transaction files or CSV, or Chavanni CSV). Preview
              shows{" "}
              <span className="font-medium text-gain">+ New</span>,{" "}
              <span className="font-medium text-accent">≈ Settles broker trades</span>,{" "}
              <span className="font-medium text-warning">? Needs answer</span>,{" "}
              <span className="font-medium">= Duplicate</span>, and{" "}
              <span className="font-medium text-warning">! Conflict</span> before
              writing anything to your ledger.
            </div>

            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept={STATEMENT_FILE_ACCEPT}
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
              className={`w-full rounded-lg border border-dashed p-8 cursor-pointer text-center transition-colors ${
                dragActive
                  ? "border-accent bg-accent-soft"
                  : "border-rule-strong bg-surface hover:border-accent"
              }`}
            >
              <UploadIcon className="w-5 h-5 mx-auto mb-2 text-accent" aria-hidden="true" />
              {files.length > 0 ? (
                <span className="block text-sm">
                  <span className="font-medium text-ink">
                    {files.length} file{files.length === 1 ? "" : "s"} queued
                  </span>{" "}
                  <span className="text-ink-muted">— click or drop to add more</span>
                </span>
              ) : (
                <span className="block text-sm text-ink-muted space-y-1">
                  <span className="block font-medium text-accent">
                    Drop statement files here or click to browse (single or multiple)
                  </span>
                  <span className="block text-2xs">
                    Supports: CAMS / KFintech MF CAS PDF · NSDL / CDSL Demat CAS PDF · Zerodha
                    Console CSV / XLSX · CDSL Easi transaction file or CSV · Chavanni CSV
                  </span>
                </span>
              )}
            </button>

            {files.length > 0 && (
              <div className="border border-rule rounded-sm bg-surface p-2.5 space-y-2">
                <div className="flex items-center justify-between text-2xs text-ink-muted px-1">
                  <span>Queued files ({files.length}, sorted by filename)</span>
                  <Button
                    onClick={clearAllFiles}
                    variant="linkDanger"
                    size="sm"
                  >
                    Clear all
                  </Button>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {files.map((f) => {
                    const id = fileId(f);
                    return (
                      <span
                        key={id}
                        className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-sm border border-rule bg-surface-raised text-xs"
                      >
                        <span className="font-medium max-w-[220px] truncate" title={maskPanText(f.name)}>
                          {maskPanText(f.name)}
                        </span>
                        <span className="text-2xs text-ink-muted">
                          ({(f.size / 1024).toFixed(1)} KB)
                        </span>
                        <IconButton
                          aria-label={`Remove ${maskPanText(f.name)}`}
                          onClick={() => removeFile(id)}
                          tone="danger"
                        >
                          <CloseIcon className="w-3.5 h-3.5" />
                        </IconButton>
                      </span>
                    );
                  })}
                </div>
              </div>
            )}

            <div className="grid grid-cols-1 md:grid-cols-2 gap-3 items-end">
              <label className="block">
                <span className="text-xs font-medium text-ink-muted">
                  CAS PDF password (if any)
                </span>
                <Input
                  type="password"
                  autoComplete="off"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Leave blank to try saved CAS passwords from Settings"
                  fieldSize="md"
                  className="mt-1 w-full"
                />
              </label>

              <label className="block">
                <span className="text-xs font-medium text-ink-muted">
                  Format override
                </span>
                <Select
                  value={sourceKind}
                  onChange={(e) => setSourceKind(e.target.value)}
                  fieldSize="md"
                  className="mt-1 w-full"
                >
                  <option value="">Auto-detect</option>
                  <option value="cas">CAS PDF (CAMS / KFintech / NSDL / CDSL)</option>
                  <option value="zerodha_tradebook">Zerodha Tradebook CSV</option>
                  <option value="zerodha_xlsx">Zerodha Tradebook XLSX</option>
                  <option value={CDSL_TILDE_SOURCE_KIND}>CDSL Easi transaction file (tilde-delimited)</option>
                  <option value={CDSL_CSV_SOURCE_KIND}>CDSL Easi Transaction-cum-Holding CSV</option>
                  <option value="chavanni_csv">Chavanni Universal CSV</option>
                </Select>
              </label>
            </div>

            <div className="flex flex-wrap items-center gap-3">
              <Button
                type="submit"
                disabled={files.length === 0 || previewing || committing}
                variant={files.length > 0 && batchItems.length === 0 ? "primary" : "secondary"}
            size="md"
              >
                <UploadIcon className="w-3.5 h-3.5" />
                <span>
                  {previewing
                    ? "Previewing…"
                    : files.length > 1
                    ? `Preview ${files.length} files`
                    : "Preview diff"}
                </span>
              </Button>
              <Button
                onClick={downloadCsvTemplate}
                variant="secondary"
                size="sm"
              >
                <DownloadIcon className="w-3.5 h-3.5" />
                <span>Download CSV template</span>
              </Button>
              {stepText && (
                <span className="text-xs text-ink-muted">
                  {stepText}
                  {previewing && previewSlow
                    ? " Still reading, or waiting for another file to finish…"
                    : ""}
                </span>
              )}
            </div>
          </form>

          {/* Collapsible Statement Export Guide */}
          <div className="cv-card overflow-hidden">
            <button
              type="button"
              onClick={() => setGuideOpen((v) => !v)}
              className="w-full px-4 py-3 flex items-center justify-between gap-2 text-left transition-colors hover:bg-surface-sunken active:bg-hover focus-visible:-outline-offset-2"
            >
              <span className="inline-flex items-center gap-2 text-sm font-medium">
                <BookIcon className="w-4 h-4 text-accent" />
                <span>How to export statements from CAMS, Zerodha &amp; CDSL</span>
              </span>
              {guideOpen ? (
                <ChevronDownIcon className="w-4 h-4 text-ink-muted" />
              ) : (
                <ChevronRightIcon className="w-4 h-4 text-ink-muted" />
              )}
            </button>
            {guideOpen && (
              <div className="px-4 pb-4 pt-2 border-t border-rule grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
                <div className="p-3 rounded-md bg-surface border border-rule space-y-1">
                  <div className="font-medium text-ink">
                    CAMS / KFintech / MFCentral (Mutual Funds)
                  </div>
                  <p className="max-w-prose text-ink-muted leading-relaxed">
                    Request a <strong>Detailed CAS PDF</strong> (not Summary) covering your full
                    transaction history since inception: a Summary CAS has no dates or prices, so
                    returns and tax cannot be worked out from it. Save your PDF password in
                    Settings → Security &amp; Secrets for automatic unlocking.
                  </p>
                </div>
                <div className="p-3 rounded-md bg-surface border border-rule space-y-1">
                  <div className="font-medium text-ink">
                    Zerodha Console (Stocks &amp; ETFs)
                  </div>
                  <p className="max-w-prose text-ink-muted leading-relaxed">
                    Go to <strong>Console → Reports → Tradebook</strong>, select Segment: Equity,
                    and export XLSX or CSV. You can drop multiple financial-year files at once —
                    Chavanni sorts and deduplicates automatically.
                  </p>
                </div>
                <div className="p-3 rounded-md bg-surface border border-rule space-y-1">
                  <div className="font-medium text-ink">
                    NSDL / CDSL Demat CAS &amp; CDSL Easi
                  </div>
                  <p className="max-w-prose text-ink-muted leading-relaxed">
                    Drop your monthly NSDL/CDSL consolidated demat CAS PDF or CDSL Easi{" "}
                    transaction file or Transaction-cum-Holding CSV to record closing balances for
                    statement reconciliation. Credits and debits that match your broker&apos;s
                    trades settle them instead of adding units; anything else is asked about before
                    adding the rows.
                  </p>
                </div>
                <div className="p-3 rounded-md bg-surface border border-rule space-y-1">
                  <div className="font-medium text-ink">
                    EPF, PPF, NPS &amp; Other Brokers
                  </div>
                  <p className="max-w-prose text-ink-muted leading-relaxed">
                    Use the <strong>Chavanni CSV template</strong> above for bulk imports
                    (including NPS scheme columns), or add contributions and interest payouts
                    directly from Holdings → Add transaction or the NPS panel.
                  </p>
                </div>
              </div>
            )}
          </div>

          <InboxErrorBanner error={error} />

          {commitResult && (
            <div
              ref={commitResultRef}
              role="status"
              tabIndex={-1}
              className="p-3 rounded-md border border-gain bg-gain-soft text-gain text-sm font-medium outline-hidden"
            >
              {commitResult}
            </div>
          )}

      {batchItems.length > 0 && (
        <InboxPreview s={s} pans={pans} accounts={accounts} privacy={privacy} />
      )}
    </div>
  );
};
