import React, { useState } from "react";
import type { components } from "../../api/schema";
import { apiJson } from "../../lib/api";
import { todayIst } from "../../lib/istDate";
import { panOptionLabel } from "../../lib/pan";

type PanDto = components["schemas"]["PanDto"];
type LoanCreateResponse = components["schemas"]["LoanCreateResponse"];

const LOAN_TYPE_OPTIONS = [
  ["home", "Home loan"],
  ["car", "Car / auto loan"],
  ["education", "Education loan"],
  ["personal", "Personal loan"],
  ["gold", "Gold loan"],
  ["las", "Loan against securities"],
  ["other", "Other loan"],
] as const;

const fieldInput =
  "mt-1 w-full rounded-[2px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] px-2.5 py-1.5 text-[13px]";
const fieldLabel = "text-[12px] font-semibold text-[var(--cv-ink-muted)]";

function newSaveKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `loan-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

export const LoanCreateForm: React.FC<{
  pans: PanDto[];
  initialPan: string;
  onSaved: (message: string) => Promise<void>;
  onError: (message: string) => void;
  onCancel?: () => void;
}> = ({ pans, initialPan, onSaved, onError, onCancel }) => {
  const [pan, setPan] = useState(initialPan || pans[0]?.pan || "");
  const [customPan, setCustomPan] = useState(pans.length === 0);
  const [name, setName] = useState("");
  const [lender, setLender] = useState("");
  const [loanType, setLoanType] = useState("home");
  const [reference, setReference] = useState("");
  const [openingPrincipal, setOpeningPrincipal] = useState("");
  const [openingDate, setOpeningDate] = useState(todayIst());
  const [openingType, setOpeningType] = useState<"LOAN_DISBURSAL" | "OPENING_LOT">("LOAN_DISBURSAL");
  const [ratePct, setRatePct] = useState("");
  const [rateType, setRateType] = useState("floating");
  const [emiAmount, setEmiAmount] = useState("");
  const [emiDay, setEmiDay] = useState("");
  const [endDate, setEndDate] = useState("");
  const [busy, setBusy] = useState(false);
  const [saveKey, setSaveKey] = useState(newSaveKey);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      const res = await apiJson<LoanCreateResponse>("/api/loans", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          save_key: saveKey,
          pan,
          name,
          lender: lender.trim() || null,
          loan_type: loanType,
          reference: reference.trim() || null,
          rate_pct: ratePct.trim() || null,
          rate_type: ratePct.trim() ? rateType : null,
          emi_amount: emiAmount.trim() || null,
          emi_day: emiDay.trim() ? Number(emiDay) : null,
          end_date: endDate || null,
          opening_principal: openingPrincipal.trim(),
          opening_date: openingDate,
          opening_event_type: openingType,
        }),
      });
      setSaveKey(newSaveKey());
      setName("");
      setLender("");
      setReference("");
      setOpeningPrincipal("");
      setRatePct("");
      setEmiAmount("");
      setEmiDay("");
      setEndDate("");
      await onSaved(`Added loan "${res.name}".`);
    } catch (err) {
      onError(err instanceof Error ? err.message : "Could not save loan.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="space-y-3 border border-[var(--cv-rule)] rounded-[2px] p-3.5 bg-[var(--cv-surface-raised)]">
      <h3 className="text-[14px] font-semibold">Add a loan</h3>
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
        <label className="block">
          <span className={fieldLabel}>Owner PAN</span>
          {pans.length > 0 && !customPan ? (
            <select
              value={pan}
              onChange={(e) => {
                if (e.target.value === "__custom__") {
                  setCustomPan(true);
                  setPan("");
                } else {
                  setPan(e.target.value);
                }
              }}
              className={fieldInput}
            >
              {pans.map((p) => (
                <option key={p.pan} value={p.pan}>
                  {panOptionLabel(p)}
                </option>
              ))}
              <option value="__custom__">Enter another PAN…</option>
            </select>
          ) : (
            <input
              required
              maxLength={10}
              value={pan}
              onChange={(e) => setPan(e.target.value.toUpperCase())}
              placeholder="ABCDE1234F"
              className={`${fieldInput} font-mono-code`}
            />
          )}
        </label>

        <label className="block">
          <span className={fieldLabel}>Loan name</span>
          <input
            required
            maxLength={140}
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="e.g. Example Bank Home Loan"
            className={fieldInput}
          />
        </label>

        <label className="block">
          <span className={fieldLabel}>Loan type</span>
          <select value={loanType} onChange={(e) => setLoanType(e.target.value)} className={fieldInput}>
            {LOAN_TYPE_OPTIONS.map(([val, lbl]) => (
              <option key={val} value={val}>
                {lbl}
              </option>
            ))}
          </select>
        </label>

        <label className="block">
          <span className={fieldLabel}>Lender (optional)</span>
          <input
            maxLength={100}
            value={lender}
            onChange={(e) => setLender(e.target.value)}
            placeholder="e.g. Example Bank"
            className={fieldInput}
          />
        </label>

        <label className="block">
          <span className={fieldLabel}>Loan account reference (optional)</span>
          <input
            autoComplete="off"
            spellCheck={false}
            maxLength={64}
            value={reference}
            onChange={(e) => setReference(e.target.value)}
            placeholder="Masked after saving"
            className={`${fieldInput} font-mono-code`}
          />
        </label>

        <label className="block">
          <span className={fieldLabel}>Entry type</span>
          <select
            value={openingType}
            onChange={(e) => setOpeningType(e.target.value as "LOAN_DISBURSAL" | "OPENING_LOT")}
            className={fieldInput}
          >
            <option value="LOAN_DISBURSAL">New disbursal</option>
            <option value="OPENING_LOT">Opening balance (existing loan)</option>
          </select>
        </label>

        <label className="block">
          <span className={fieldLabel}>Principal amount (₹)</span>
          <input
            required
            inputMode="decimal"
            value={openingPrincipal}
            onChange={(e) => setOpeningPrincipal(e.target.value)}
            placeholder="2500000"
            className={fieldInput}
          />
        </label>

        <label className="block">
          <span className={fieldLabel}>Disbursal / balance date</span>
          <input
            required
            type="date"
            value={openingDate}
            onChange={(e) => setOpeningDate(e.target.value)}
            className={fieldInput}
          />
        </label>

        <label className="block">
          <span className={fieldLabel}>Annual interest rate % (optional)</span>
          <input
            inputMode="decimal"
            value={ratePct}
            onChange={(e) => setRatePct(e.target.value)}
            placeholder="8.50"
            className={fieldInput}
          />
        </label>

        <label className="block">
          <span className={fieldLabel}>Rate type</span>
          <select value={rateType} onChange={(e) => setRateType(e.target.value)} className={fieldInput}>
            <option value="floating">Floating</option>
            <option value="fixed">Fixed</option>
          </select>
        </label>

        <label className="block">
          <span className={fieldLabel}>Monthly EMI (₹, optional)</span>
          <input
            inputMode="decimal"
            value={emiAmount}
            onChange={(e) => setEmiAmount(e.target.value)}
            placeholder="21700"
            className={fieldInput}
          />
        </label>

        <label className="block">
          <span className={fieldLabel}>EMI day of month (1–31, optional)</span>
          <input
            type="number"
            min={1}
            max={31}
            value={emiDay}
            onChange={(e) => setEmiDay(e.target.value)}
            placeholder="5"
            className={fieldInput}
          />
        </label>

        <label className="block">
          <span className={fieldLabel}>Expected end date (optional)</span>
          <input
            type="date"
            value={endDate}
            onChange={(e) => setEndDate(e.target.value)}
            className={fieldInput}
          />
        </label>
      </div>

      <div className="flex flex-wrap items-center gap-2 pt-1">
        <button
          type="submit"
          disabled={busy}
          className="px-3 py-1.5 rounded-[2px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] text-[13px] font-semibold disabled:opacity-60"
        >
          {busy ? "Saving…" : "Save loan"}
        </button>
        {onCancel && (
          <button
            type="button"
            onClick={onCancel}
            className="px-3 py-1.5 rounded-[2px] border border-[var(--cv-rule-strong)] text-[13px]"
          >
            Cancel
          </button>
        )}
      </div>
    </form>
  );
};
