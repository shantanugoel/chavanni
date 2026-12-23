import { Upload } from "lucide-react";
import React, { useState } from "react";
import type { components } from "../../api/schema";
import { apiJson } from "../../lib/api";
import { panOptionLabel } from "../../lib/pan";
import { Money } from "../money/Money";

type PanDto = components["schemas"]["PanDto"];
type LoanDto = components["schemas"]["LoanDto"];
type BankStatementDetectResponse = components["schemas"]["BankStatementDetectResponse"];
type ConfirmDetectedLoansResponse = components["schemas"]["ConfirmDetectedLoansResponse"];

interface CandidateDraft {
  selected: boolean;
  existingLoanId: string; // "" means create new loan
  name: string;
  lender: string;
  loanType: string;
  openingPrincipal: string;
  ratePct: string;
  reference: string;
}

const fieldInput =
  "mt-1 w-full rounded-[2px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] px-2 py-1 text-[12px]";

export const LoanEmiDetectorPanel: React.FC<{
  pans: PanDto[];
  initialPan: string;
  selectedPanId?: string;
  existingLoans: LoanDto[];
  privacy: boolean;
  onConfirmed: (message: string) => Promise<void>;
  onError: (message: string) => void;
  onClose?: () => void;
}> = ({ pans, initialPan, selectedPanId, existingLoans, privacy, onConfirmed, onError, onClose }) => {
  const [pan, setPan] = useState(initialPan || pans[0]?.pan || "");
  const [file, setFile] = useState<File | null>(null);
  const [scanning, setScanning] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [result, setResult] = useState<BankStatementDetectResponse | null>(null);
  const [drafts, setDrafts] = useState<Record<string, CandidateDraft>>({});

  async function scanFile(e: React.FormEvent) {
    e.preventDefault();
    if (!file) {
      onError("Choose a bank statement CSV or XLSX file first.");
      return;
    }
    setScanning(true);
    try {
      const form = new FormData();
      form.append("file", file);
      if (selectedPanId) form.append("pan_id", selectedPanId);
      const res = await apiJson<BankStatementDetectResponse>("/api/loans/detect-bank-statement", {
        method: "POST",
        body: form,
      });
      setResult(res);
      const nextDrafts: Record<string, CandidateDraft> = {};
      for (const c of res.candidates) {
        nextDrafts[c.candidate_id] = {
          selected: c.confidence !== "low",
          existingLoanId: c.matched_loan_id ? String(c.matched_loan_id) : "",
          name: c.suggested_name,
          lender: c.lender,
          loanType: c.loan_type,
          openingPrincipal: "",
          ratePct: "",
          reference: "",
        };
      }
      setDrafts(nextDrafts);
    } catch (err) {
      onError(err instanceof Error ? err.message : "Could not scan the bank statement.");
    } finally {
      setScanning(false);
    }
  }

  async function confirmSelected() {
    if (!result) return;
    const chosen = result.candidates.filter((c) => drafts[c.candidate_id]?.selected);
    if (chosen.length === 0) {
      onError("Select at least one detected loan candidate to confirm.");
      return;
    }
    if (!pan) {
      onError("Choose an owner PAN before confirming.");
      return;
    }
    setConfirming(true);
    try {
      const items = chosen.map((c) => {
        const d = drafts[c.candidate_id];
        const newPayments = c.payments.filter((p) => !p.already_recorded);
        const paymentsPayload = (newPayments.length > 0 ? newPayments : c.payments).map((p) => ({
          trade_date: p.trade_date,
          amount: p.amount,
          narration: p.narration,
        }));
        if (d.existingLoanId) {
          return {
            existing_loan_id: Number(d.existingLoanId),
            payments: paymentsPayload,
          };
        }
        return {
          name: d.name.trim() || c.suggested_name,
          lender: d.lender.trim() || c.lender,
          loan_type: d.loanType || c.loan_type,
          reference: d.reference.trim() || null,
          rate_pct: d.ratePct.trim() || null,
          emi_amount: c.typical_amount,
          emi_day: c.typical_day,
          opening_principal: d.openingPrincipal.trim() || null,
          payments: paymentsPayload,
        };
      });
      const res = await apiJson<ConfirmDetectedLoansResponse>("/api/loans/confirm-detected", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pan, items }),
      });
      setResult(null);
      setFile(null);
      setDrafts({});
      await onConfirmed(
        `Confirmed ${res.loans_created} new loan${res.loans_created === 1 ? "" : "s"} and ` +
          `${res.payments_added} EMI payment${res.payments_added === 1 ? "" : "s"}` +
          (res.payments_skipped ? ` (${res.payments_skipped} already recorded skipped).` : ".")
      );
    } catch (err) {
      onError(err instanceof Error ? err.message : "Could not save detected loans.");
    } finally {
      setConfirming(false);
    }
  }

  return (
    <section
      aria-label="Detect loans from bank statement"
      className="space-y-3 border border-[var(--cv-rule)] rounded-[2px] p-3.5 bg-[var(--cv-surface-raised)]"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="text-[14px] font-semibold">Detect loans &amp; EMIs from a bank statement</h3>
          <p className="text-[12px] text-[var(--cv-ink-muted)] mt-0.5">
            Scans local CSV or XLSX bank statements for recurring EMI/NACH loan debits while skipping
            SIPs, utilities, and card bills. Nothing is written until you review and confirm.
          </p>
        </div>
        {onClose && (
          <button
            type="button"
            onClick={onClose}
            className="text-[12px] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)] underline"
          >
            Close
          </button>
        )}
      </div>

      <form onSubmit={scanFile} className="flex flex-wrap items-end gap-3">
        <label className="block min-w-[200px] flex-1">
          <span className="text-[12px] font-semibold text-[var(--cv-ink-muted)]">
            Bank statement file (CSV or XLSX)
          </span>
          <input
            type="file"
            accept=".csv,.xlsx,.tsv,.txt"
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            className="mt-1 block w-full text-[12px] file:mr-2 file:rounded-[2px] file:border file:border-[var(--cv-rule-strong)] file:bg-[var(--cv-surface)] file:px-2.5 file:py-1 file:text-[12px] file:font-semibold"
          />
        </label>
        <button
          type="submit"
          disabled={scanning || !file}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[2px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] text-[13px] font-semibold disabled:opacity-60"
        >
          <Upload className="w-3.5 h-3.5" />
          <span>{scanning ? "Scanning…" : "Scan for EMIs"}</span>
        </button>
      </form>

      {result && (
        <div className="space-y-3 border-t border-[var(--cv-rule)] pt-3">
          <div className="text-[12px] text-[var(--cv-ink-muted)]">
            Scanned <strong className="text-[var(--cv-ink)]">{result.rows_scanned}</strong> rows (
            {result.debit_rows_scanned} debits
            {result.suppressed_non_loan_rows > 0
              ? `, skipped ${result.suppressed_non_loan_rows} recurring non-loan debits such as SIPs/utilities`
              : ""}
            ). Found{" "}
            <strong className="text-[var(--cv-ink)]">{result.candidates.length}</strong>{" "}
            candidate{result.candidates.length === 1 ? "" : "s"}.
          </div>

          {(result.warnings ?? []).map((w) => (
            <p key={w} className="text-[12px] text-[var(--cv-warning)]">
              {w}
            </p>
          ))}

          {result.candidates.length === 0 ? (
            <p className="text-[13px] text-[var(--cv-ink-muted)]">
              No recurring loan EMIs were detected in this file. You can add loans manually or import
              a Chavanni CSV with <code className="font-mono-code">kind=loan</code>.
            </p>
          ) : (
            <>
              {pans.length > 0 && (
                <label className="block max-w-xs">
                  <span className="text-[12px] font-semibold text-[var(--cv-ink-muted)]">
                    Assign confirmed loans to PAN
                  </span>
                  <select
                    value={pan}
                    onChange={(e) => setPan(e.target.value)}
                    className={fieldInput}
                  >
                    {pans.map((p) => (
                      <option key={p.pan} value={p.pan}>
                        {panOptionLabel(p)}
                      </option>
                    ))}
                  </select>
                </label>
              )}

              <div className="space-y-2.5">
                {result.candidates.map((c) => {
                  const d = drafts[c.candidate_id];
                  if (!d) return null;
                  const newCount = c.payments.filter((p) => !p.already_recorded).length;
                  const dupCount = c.payments.length - newCount;
                  return (
                    <div
                      key={c.candidate_id}
                      className="border border-[var(--cv-rule)] rounded-[2px] p-3 bg-[var(--cv-surface)] space-y-2"
                    >
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <label className="flex items-start gap-2 cursor-pointer">
                          <input
                            type="checkbox"
                            checked={d.selected}
                            onChange={(e) =>
                              setDrafts((prev) => ({
                                ...prev,
                                [c.candidate_id]: { ...d, selected: e.target.checked },
                              }))
                            }
                            className="mt-1"
                          />
                          <div>
                            <div className="text-[13px] font-semibold flex flex-wrap items-center gap-2">
                              <span>{c.suggested_name}</span>
                              <span className="px-1.5 py-0.5 rounded-[2px] border border-[var(--cv-rule)] text-[10px] uppercase font-mono-code">
                                {c.confidence} confidence
                              </span>
                            </div>
                            <div className="text-[12px] text-[var(--cv-ink-muted)]">
                              Typical EMI <Money value={c.typical_amount} privacy={privacy} decimals={2} /> · day{" "}
                              {c.typical_day} · {c.occurrences_count} debit
                              {c.occurrences_count === 1 ? "" : "s"} across {c.distinct_months} month
                              {c.distinct_months === 1 ? "" : "s"}
                              {dupCount > 0 && ` · ${newCount} new, ${dupCount} already recorded`}
                            </div>
                            <div className="text-[11px] text-[var(--cv-ink-muted)] font-mono-code mt-0.5">
                              {c.reasons.join(" · ")}
                            </div>
                            <div className="text-[11px] text-[var(--cv-ink-muted)] truncate max-w-xl">
                              Sample: {c.sample_narration}
                            </div>
                          </div>
                        </label>
                      </div>

                      {d.selected && (
                        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2 pt-2 border-t border-[var(--cv-rule)]">
                          {existingLoans.length > 0 && (
                            <label className="block">
                              <span className="text-[11px] font-semibold text-[var(--cv-ink-muted)]">
                                Target loan
                              </span>
                              <select
                                value={d.existingLoanId}
                                onChange={(e) =>
                                  setDrafts((prev) => ({
                                    ...prev,
                                    [c.candidate_id]: { ...d, existingLoanId: e.target.value },
                                  }))
                                }
                                className={fieldInput}
                              >
                                <option value="">Create new loan</option>
                                {existingLoans.map((ln) => (
                                  <option key={ln.instrument_id} value={String(ln.instrument_id)}>
                                    Attach to: {ln.name}
                                  </option>
                                ))}
                              </select>
                            </label>
                          )}

                          {!d.existingLoanId && (
                            <>
                              <label className="block">
                                <span className="text-[11px] font-semibold text-[var(--cv-ink-muted)]">
                                  Loan name
                                </span>
                                <input
                                  value={d.name}
                                  onChange={(e) =>
                                    setDrafts((prev) => ({
                                      ...prev,
                                      [c.candidate_id]: { ...d, name: e.target.value },
                                    }))
                                  }
                                  className={fieldInput}
                                />
                              </label>
                              <label className="block">
                                <span className="text-[11px] font-semibold text-[var(--cv-ink-muted)]">
                                  Opening principal (₹, optional)
                                </span>
                                <input
                                  inputMode="decimal"
                                  placeholder="Leave blank if unknown"
                                  value={d.openingPrincipal}
                                  onChange={(e) =>
                                    setDrafts((prev) => ({
                                      ...prev,
                                      [c.candidate_id]: { ...d, openingPrincipal: e.target.value },
                                    }))
                                  }
                                  className={fieldInput}
                                />
                              </label>
                              <label className="block">
                                <span className="text-[11px] font-semibold text-[var(--cv-ink-muted)]">
                                  Rate % (optional)
                                </span>
                                <input
                                  inputMode="decimal"
                                  placeholder="e.g. 8.50"
                                  value={d.ratePct}
                                  onChange={(e) =>
                                    setDrafts((prev) => ({
                                      ...prev,
                                      [c.candidate_id]: { ...d, ratePct: e.target.value },
                                    }))
                                  }
                                  className={fieldInput}
                                />
                              </label>
                            </>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  disabled={confirming}
                  onClick={confirmSelected}
                  className="px-3 py-1.5 rounded-[2px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] text-[13px] font-semibold disabled:opacity-60"
                >
                  {confirming ? "Saving…" : "Confirm selected loans & EMIs"}
                </button>
                <span className="text-[11.5px] text-[var(--cv-ink-muted)]">
                  Detected EMIs are recorded without guessing principal/interest split; enter your
                  statement balance anytime.
                </span>
              </div>
            </>
          )}
        </div>
      )}
    </section>
  );
};
