import { Plus, Search } from "lucide-react";
import React, { useCallback, useEffect, useRef, useState } from "react";
import type { components } from "../../api/schema";
import { apiJson } from "../../lib/api";
import { todayIst } from "../../lib/istDate";
import { Money } from "../money/Money";
import { LoanCreateForm } from "./LoanCreateForm";
import { LoanEmiDetectorPanel } from "./LoanEmiDetectorPanel";

type MetaResponse = components["schemas"]["MetaResponse"];
type LoanSummaryResponse = components["schemas"]["LoanSummaryResponse"];
type LoanDto = components["schemas"]["LoanDto"];

const fieldInput =
  "mt-1 w-full rounded-[2px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] px-2 py-1 text-[12px]";
const btn =
  "inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-[2px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] text-[12px] font-semibold hover:border-[var(--cv-accent)]";

export const LoansPanel: React.FC<{
  privacy: boolean;
  selectedPan?: string;
  onChanged?: () => Promise<void> | void;
}> = ({ privacy, selectedPan, onChanged }) => {
  const [meta, setMeta] = useState<MetaResponse | null>(null);
  const [summary, setSummary] = useState<LoanSummaryResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [mode, setMode] = useState<"none" | "create" | "detect">("none");
  const [showClosed, setShowClosed] = useState(false);
  const [activeLoanId, setActiveLoanId] = useState<number | null>(null);
  const [evType, setEvType] = useState("LOAN_PAYMENT");
  const [evDate, setEvDate] = useState(todayIst());
  const [evAmount, setEvAmount] = useState("");
  const [evPrincipal, setEvPrincipal] = useState("");
  const [evInterest, setEvInterest] = useState("");
  const [evBusy, setEvBusy] = useState(false);
  const reqSeq = useRef(0);

  const load = useCallback(
    async (signal?: AbortSignal) => {
      const seq = ++reqSeq.current;
      try {
        const qs = selectedPan ? `?pan_id=${encodeURIComponent(selectedPan)}` : "";
        const [m, s] = await Promise.all([
          apiJson<MetaResponse>("/api/meta", signal ? { signal } : undefined),
          apiJson<LoanSummaryResponse>(`/api/loans/summary${qs}`, signal ? { signal } : undefined),
        ]);
        if (signal?.aborted || seq !== reqSeq.current) return;
        setMeta(m);
        setSummary(s);
        setError(null);
      } catch (err) {
        if (signal?.aborted || seq !== reqSeq.current) return;
        if ((err as { name?: string } | null)?.name === "AbortError") return;
        setError(err instanceof Error ? err.message : "Could not load loans.");
      } finally {
        if (!signal?.aborted && seq === reqSeq.current) setLoading(false);
      }
    },
    [selectedPan]
  );

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  const pans = meta?.pans ?? [];
  const initialPan =
    (selectedPan ? pans.find((p) => p.pan_id === selectedPan)?.pan : undefined) ||
    pans.find((p) => p.is_primary)?.pan ||
    pans[0]?.pan ||
    "";

  const refresh = async (msg: string) => {
    setError(null);
    setNotice(msg);
    setMode("none");
    await onChanged?.();
    await load();
  };

  const loans = (summary?.loans ?? []).filter((ln) => showClosed || ln.is_open);
  const selectedLoan: LoanDto | null =
    (summary?.loans ?? []).find((ln) => ln.instrument_id === activeLoanId) ?? null;

  function openLoanAction(ln: LoanDto) {
    setActiveLoanId((prev) => (prev === ln.instrument_id ? null : ln.instrument_id));
    setEvType("LOAN_PAYMENT");
    setEvDate(todayIst());
    setEvAmount(ln.emi_amount ?? "");
    setEvPrincipal(ln.suggested_next_principal ?? "");
    setEvInterest(ln.suggested_next_interest ?? "");
  }

  async function submitLoanEvent(e: React.FormEvent, ln: LoanDto) {
    e.preventDefault();
    setEvBusy(true);
    setError(null);
    try {
      await apiJson(`/api/loans/${ln.instrument_id}/events`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          account_id: ln.account_id,
          event_type: evType,
          trade_date: evDate,
          amount: evAmount.trim(),
          principal_part: evType === "LOAN_PAYMENT" && evPrincipal.trim() ? evPrincipal.trim() : null,
          interest_part: evType === "LOAN_PAYMENT" && evInterest.trim() ? evInterest.trim() : null,
        }),
      });
      await refresh(`Recorded ${evType} on "${ln.name}".`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not record loan event.");
    } finally {
      setEvBusy(false);
    }
  }

  return (
    <div className="space-y-4" data-testid="loans-panel">
      {/* Summary metrics strip */}
      <div className="cv-card p-4 grid grid-cols-2 lg:grid-cols-4 gap-4">
        <div>
          <div className="font-mono-code text-[10px] uppercase tracking-[0.12em] text-[var(--cv-ink-muted)]">
            Total Outstanding
          </div>
          <div className="text-[19px] font-semibold mt-1 tabular-nums">
            <Money value={summary?.total_outstanding ?? "0.00"} privacy={privacy} />
          </div>
          <div className="text-[11.5px] text-[var(--cv-ink-muted)]">
            {summary?.open_loans_count ?? 0} open loan{(summary?.open_loans_count ?? 0) === 1 ? "" : "s"}
          </div>
        </div>
        <div>
          <div className="font-mono-code text-[10px] uppercase tracking-[0.12em] text-[var(--cv-ink-muted)]">
            Monthly EMIs
          </div>
          <div className="text-[19px] font-semibold mt-1 tabular-nums">
            <Money value={summary?.total_monthly_emi ?? "0.00"} privacy={privacy} />
          </div>
          <div className="text-[11.5px] text-[var(--cv-ink-muted)]">Scheduled monthly outflow</div>
        </div>
        <div>
          <div className="font-mono-code text-[10px] uppercase tracking-[0.12em] text-[var(--cv-ink-muted)]">
            Principal Paid
          </div>
          <div className="text-[19px] font-semibold mt-1 tabular-nums">
            <Money value={summary?.total_principal_paid ?? "0.00"} privacy={privacy} />
          </div>
          <div className="text-[11.5px] text-[var(--cv-ink-muted)]">Recorded principal reduction</div>
        </div>
        <div>
          <div className="font-mono-code text-[10px] uppercase tracking-[0.12em] text-[var(--cv-ink-muted)]">
            Interest Paid
          </div>
          <div className="text-[19px] font-semibold mt-1 tabular-nums">
            <Money value={summary?.total_interest_paid ?? "0.00"} privacy={privacy} />
          </div>
          <div className="text-[11.5px] text-[var(--cv-ink-muted)]">Across recorded EMI splits</div>
        </div>
      </div>

      {/* Action bar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setMode((m) => (m === "create" ? "none" : "create"))}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[2px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] text-[13px] font-semibold"
          >
            <Plus className="w-3.5 h-3.5" />
            <span>Add loan</span>
          </button>
          <button
            type="button"
            onClick={() => setMode((m) => (m === "detect" ? "none" : "detect"))}
            className={btn}
          >
            <Search className="w-3.5 h-3.5" />
            <span>Detect EMIs from bank statement</span>
          </button>
        </div>
        <label className="inline-flex items-center gap-1.5 text-[12px] text-[var(--cv-ink-muted)] cursor-pointer">
          <input
            type="checkbox"
            checked={showClosed}
            onChange={(e) => setShowClosed(e.target.checked)}
          />
          <span>Show closed loans</span>
        </label>
      </div>

      {notice && (
        <div
          role="status"
          className="p-2.5 rounded-[2px] border border-[var(--cv-gain)] bg-[var(--cv-gain-soft)] text-[var(--cv-gain)] text-[13px] font-semibold"
        >
          {notice}
        </div>
      )}
      {error && (
        <div
          role="alert"
          className="p-2.5 rounded-[2px] border border-[var(--cv-error)] bg-[var(--cv-error-soft)] text-[var(--cv-error)] text-[13px]"
        >
          {error}
        </div>
      )}

      {(summary?.pledge_hints?.length ?? 0) > 0 && (
        <div className="cv-card p-3 border-l-2 border-l-[var(--cv-warning)] text-[12.5px]">
          <div className="font-semibold">Possible loan against securities detected</div>
          <p className="text-[var(--cv-ink-muted)] mt-0.5">
            Pledge or lien markers appear in your imported statements for{" "}
            {(summary?.pledge_hints ?? []).map((h) => h.instrument_name).join(", ")}. If you hold a Loan
            Against Mutual Funds or Shares, add it here so net worth reflects the liability.
          </p>
        </div>
      )}

      {mode === "create" && (
        <LoanCreateForm
          pans={pans}
          initialPan={initialPan}
          onSaved={refresh}
          onError={(msg) => setError(msg)}
          onCancel={() => setMode("none")}
        />
      )}

      {mode === "detect" && (
        <LoanEmiDetectorPanel
          pans={pans}
          initialPan={initialPan}
          selectedPanId={selectedPan}
          existingLoans={summary?.loans ?? []}
          privacy={privacy}
          onConfirmed={refresh}
          onError={(msg) => setError(msg)}
          onClose={() => setMode("none")}
        />
      )}

      {loading ? (
        <div className="cv-card p-6 text-[13px] text-[var(--cv-ink-muted)]">Loading loans…</div>
      ) : loans.length === 0 ? (
        <div className="cv-card p-6 space-y-2 text-[13px]">
          <p className="font-semibold">No loans recorded yet.</p>
          <p className="text-[var(--cv-ink-muted)]">
            Track home, car, education, personal, or securities loans so Overview shows true Net
            Worth (Assets minus Loans) without affecting investment TWR or XIRR. Add a loan manually,
            upload a bank statement CSV/XLSX to auto-detect recurring EMIs, or import a Chavanni CSV
            with <code className="font-mono-code">kind=loan</code>.
          </p>
        </div>
      ) : (
        <div className="cv-card overflow-x-auto">
          <table className="w-full text-left border-collapse text-[13px]">
            <thead>
              <tr className="border-b border-[var(--cv-rule-strong)] bg-[var(--cv-surface-sunken)] font-mono-code text-[10.5px] uppercase tracking-wider text-[var(--cv-ink-muted)]">
                <th className="py-2.5 px-3">Loan</th>
                <th className="py-2.5 px-3">Type</th>
                <th className="py-2.5 px-3 text-right">Rate</th>
                <th className="py-2.5 px-3 text-right">Monthly EMI</th>
                <th className="py-2.5 px-3 text-right">Outstanding</th>
                <th className="py-2.5 px-3 text-right">Interest Paid</th>
                <th className="py-2.5 px-3 text-right">Actions</th>
              </tr>
            </thead>
            <tbody>
              {loans.map((ln) => (
                <React.Fragment key={ln.instrument_id}>
                  <tr className="border-b border-[var(--cv-rule)] hover:bg-[var(--cv-surface-sunken)]/40">
                    <td className="py-2.5 px-3">
                      <div className="font-semibold">{ln.name}</div>
                      <div className="text-[11.5px] text-[var(--cv-ink-muted)]">
                        {ln.lender || ln.account_label}
                        {ln.reference_masked && !privacy && ` · ${ln.reference_masked}`}
                        {!ln.is_open && " · Closed"}
                      </div>
                      {ln.quality_note && (
                        <div className="text-[11px] text-[var(--cv-warning)] mt-0.5">
                          {ln.quality_note}
                        </div>
                      )}
                    </td>
                    <td className="py-2.5 px-3 text-[12px]">{ln.loan_type_label}</td>
                    <td className="py-2.5 px-3 text-right font-mono-code text-[12px]">
                      {ln.rate_pct ? `${ln.rate_pct}%` : "—"}
                    </td>
                    <td className="py-2.5 px-3 text-right tabular-nums">
                      <Money value={ln.emi_amount} privacy={privacy} />
                    </td>
                    <td className="py-2.5 px-3 text-right font-semibold tabular-nums">
                      <Money value={ln.outstanding_principal} privacy={privacy} />
                    </td>
                    <td className="py-2.5 px-3 text-right tabular-nums">
                      <Money value={ln.total_interest_paid} privacy={privacy} />
                    </td>
                    <td className="py-2.5 px-3 text-right">
                      <button type="button" onClick={() => openLoanAction(ln)} className={btn}>
                        {selectedLoan?.instrument_id === ln.instrument_id ? "Close" : "Record / details"}
                      </button>
                    </td>
                  </tr>

                  {selectedLoan?.instrument_id === ln.instrument_id && (
                    <tr className="border-b border-[var(--cv-rule)] bg-[var(--cv-surface-sunken)]/30">
                      <td colSpan={7} className="p-3.5 space-y-3">
                        <form
                          onSubmit={(e) => submitLoanEvent(e, ln)}
                          className="space-y-2.5 border border-[var(--cv-rule)] rounded-[2px] p-3 bg-[var(--cv-surface)]"
                        >
                          <div className="font-semibold text-[13px]">
                            Record payment, prepayment, or statement balance
                          </div>
                          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-2">
                            <label className="block">
                              <span className="text-[11px] font-semibold text-[var(--cv-ink-muted)]">
                                Event
                              </span>
                              <select
                                value={evType}
                                onChange={(e) => setEvType(e.target.value)}
                                className={fieldInput}
                              >
                                <option value="LOAN_PAYMENT">EMI payment</option>
                                <option value="LOAN_PREPAYMENT">Prepayment (principal)</option>
                                <option value="VALUATION">Statement balance</option>
                                <option value="LOAN_DISBURSAL">Top-up / disbursal</option>
                                <option value="LOAN_CHARGE">Fee / charge</option>
                              </select>
                            </label>
                            <label className="block">
                              <span className="text-[11px] font-semibold text-[var(--cv-ink-muted)]">
                                Date
                              </span>
                              <input
                                required
                                type="date"
                                value={evDate}
                                onChange={(e) => setEvDate(e.target.value)}
                                className={fieldInput}
                              />
                            </label>
                            <label className="block">
                              <span className="text-[11px] font-semibold text-[var(--cv-ink-muted)]">
                                {evType === "VALUATION" ? "Outstanding balance (₹)" : "Amount (₹)"}
                              </span>
                              <input
                                required
                                inputMode="decimal"
                                value={evAmount}
                                onChange={(e) => setEvAmount(e.target.value)}
                                className={fieldInput}
                              />
                            </label>
                            {evType === "LOAN_PAYMENT" && (
                              <>
                                <label className="block">
                                  <span className="text-[11px] font-semibold text-[var(--cv-ink-muted)]">
                                    Principal part (₹, optional)
                                  </span>
                                  <input
                                    inputMode="decimal"
                                    value={evPrincipal}
                                    onChange={(e) => setEvPrincipal(e.target.value)}
                                    className={fieldInput}
                                  />
                                </label>
                                <label className="block">
                                  <span className="text-[11px] font-semibold text-[var(--cv-ink-muted)]">
                                    Interest part (₹, optional)
                                  </span>
                                  <input
                                    inputMode="decimal"
                                    value={evInterest}
                                    onChange={(e) => setEvInterest(e.target.value)}
                                    className={fieldInput}
                                  />
                                </label>
                              </>
                            )}
                          </div>
                          {evType === "LOAN_PAYMENT" && ln.suggested_next_principal && (
                            <p className="text-[11px] text-[var(--cv-ink-muted)]">
                              Suggested reducing-balance split prefilled — verify against your lender
                              statement before saving.
                            </p>
                          )}
                          <button
                            type="submit"
                            disabled={evBusy}
                            className="px-3 py-1 rounded-[2px] bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] text-[12px] font-semibold disabled:opacity-60"
                          >
                            {evBusy ? "Saving…" : "Save entry"}
                          </button>
                        </form>

                        {Object.keys(ln.fy_interest_paid ?? {}).length > 0 && (
                          <div className="text-[12px]">
                            <span className="font-semibold">Interest paid by FY: </span>
                            {Object.entries(ln.fy_interest_paid ?? {}).map(([fy, amt]) => (
                              <span key={fy} className="mr-3 font-mono-code">
                                FY {fy}: <Money value={amt} privacy={privacy} decimals={2} />
                              </span>
                            ))}
                          </div>
                        )}
                      </td>
                    </tr>
                  )}
                </React.Fragment>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
};

export default LoansPanel;
