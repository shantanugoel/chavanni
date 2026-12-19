import { Search } from "lucide-react";
import React, { useEffect, useMemo, useRef, useState } from "react";
import type { components } from "../../api/schema";
import { ApiError, type Shortfall } from "../../lib/api";
import { todayIst } from "../../lib/istDate";
import { makeSaveKey } from "../../lib/saveKey";
import { ShortfallNotice } from "../common/ShortfallNotice";
import { RightPanel } from "../shell/RightPanel";
import { chosenAccountId, eventTypeForKind } from "../../lib/manualAccounts";
import { ManualEventFields } from "./ManualEventFields";

type InstrumentSearchDto = components["schemas"]["InstrumentSearchDto"];
type PanDto = components["schemas"]["PanDto"];
type AccountDto = components["schemas"]["AccountDto"];

export interface ManualPrefill {
  kind: string;
  name: string;
  isin: string;
  ticker: string;
  price: string;
}

export interface ManualEntryResult {
  account_label?: string | null;
  account_external_id?: string | null;
}

export interface ManualEventPanelProps {
  open: boolean;
  pans: PanDto[];
  accounts?: AccountDto[];
  prefill?: ManualPrefill | null;
  privacy?: boolean;
  onClose: () => void;
  onSaved?: (message: string) => void;
  onAddManualEvent: (
    payload: Record<string, string | boolean>
  ) => Promise<ManualEntryResult | void>;
}

export const ManualEventPanel: React.FC<ManualEventPanelProps> = ({
  open,
  pans,
  accounts = [],
  prefill = null,
  privacy = false,
  onClose,
  onSaved,
  onAddManualEvent,
}) => {
  const [busy, setBusy] = useState(false);
  const [formErr, setFormErr] = useState<string | null>(null);
  const [manualShortfall, setManualShortfall] = useState<{
    shortfalls: Shortfall[];
    message: string;
  } | null>(null);
  const [sharedFolio, setSharedFolio] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<InstrumentSearchDto[]>([]);
  const [dropdownOpen, setDropdownOpen] = useState(false);
  const [customPanMode, setCustomPanMode] = useState(false);
  const [saveKey, setSaveKey] = useState(() => makeSaveKey());
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const formSignatureRef = useRef<string | null>(null);

  const [mForm, setMForm] = useState({
    pan: pans[0]?.pan || "",
    kind: "equity",
    name: "",
    ticker: "",
    isin: "",
    event_type: "BUY",
    trade_date: todayIst(),
    quantity: "1",
    price: "",
    amount: "",
    fees: "0",
    employee_amount: "",
    employer_amount: "",
    taxable_corpus: "",
    account_id: "",
    account_external_id: "",
  });

  useEffect(() => {
    if (!mForm.pan && pans[0]?.pan) {
      setMForm((prev) => ({ ...prev, pan: pans[0].pan }));
    }
  }, [pans, mForm.pan]);

  useEffect(() => {
    if (open) {
      setFormErr(null);
      setManualShortfall(null);
      setSearchResults([]);
      setCustomPanMode(pans.length === 0);
      if (prefill) {
        setSearchQuery(prefill.name);
        setMForm((prev) => ({
          ...prev,
          kind: prefill.kind,
          name: prefill.name,
          isin: prefill.isin,
          ticker: prefill.ticker,
          price: prefill.price,
          event_type: eventTypeForKind(prefill.kind, "BUY"),
        }));
      } else {
        setSearchQuery("");
      }
      setTimeout(() => searchInputRef.current?.focus(), 50);
    }
    // Deliberately not keyed on pans/accounts: a data refresh while this form is open keeps the
    // same save key, so pressing Save again after a lost answer does not record a second entry.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, prefill]);

  // Editing any form field while a shortfall notice is open clears the notice, so confirming
  // always sends the values currently in the form.
  useEffect(() => {
    setManualShortfall(null);
    setSharedFolio(null);
  }, [mForm]);

  // A new key only when this entry really changed (person cleared/changed, fields edited) or
  // after an answered save clears the form; prop/list reloads leave mForm and the key untouched.
  const formSignature = JSON.stringify(mForm);
  useEffect(() => {
    if (formSignatureRef.current === null) {
      formSignatureRef.current = formSignature;
      return;
    }
    if (formSignatureRef.current === formSignature) return;
    formSignatureRef.current = formSignature;
    setSaveKey(makeSaveKey());
  }, [formSignature]);

  useEffect(() => {
    if (!open) return;
    const q = searchQuery.trim();
    if (!q || (prefill && q === prefill.name)) {
      setSearchResults([]);
      return;
    }
    const timer = setTimeout(async () => {
      try {
        const res = await fetch(`/api/instruments/search?q=${encodeURIComponent(q)}`);
        if (res.ok) {
          const rows = (await res.json()) as InstrumentSearchDto[];
          setSearchResults(rows);
          setDropdownOpen(true);
        }
      } catch {
        // ignore transient search errors
      }
    }, 180);
    return () => clearTimeout(timer);
  }, [open, searchQuery, prefill]);

  const computedAmount = useMemo(() => {
    const q = Number(mForm.quantity || "0");
    const p = Number(mForm.price || "0");
    if (Number.isFinite(q) && Number.isFinite(p) && q > 0 && p > 0) {
      return q * p;
    }
    return null;
  }, [mForm.quantity, mForm.price]);

  const buildManualPayload = () => {
    const q = Number(mForm.quantity || "1");
    const p = Number(mForm.price || "0");
    const amt =
      mForm.amount ||
      (Number.isFinite(q) && Number.isFinite(p) ? (q * p).toFixed(2) : "0.00");
    const payload: Record<string, string> = { ...mForm, amount: amt };
    // The picked account counts; a name is sent only without one.
    const accountId = chosenAccountId(accounts, mForm);
    if (accountId) payload.account_id = accountId;
    else delete payload.account_id;
    if (accountId || !payload.account_external_id.trim()) delete payload.account_external_id;
    if (!(mForm.kind === "epf" && mForm.event_type === "CONTRIBUTION")) {
      delete payload.employee_amount;
      delete payload.employer_amount;
    }
    if (!(mForm.kind === "epf" && mForm.event_type === "OPENING_LOT")) {
      delete payload.taxable_corpus;
    }
    payload.save_key = saveKey;
    return payload;
  };

  const sendManual = async (payload: Record<string, string | boolean>) => {
    setBusy(true);
    setFormErr(null);
    try {
      const result = await onAddManualEvent(payload);
      setSaveKey(makeSaveKey());
      const accountLabel = result?.account_label?.trim();
      if (accountLabel) onSaved?.(`Saved in ${accountLabel}`);
      setManualShortfall(null);
      setSharedFolio(null);
      setMForm((prev) => ({
        ...prev,
        name: "",
        ticker: "",
        isin: "",
        price: "",
        amount: "",
        employee_amount: "",
        employer_amount: "",
        taxable_corpus: "",
      }));
      onClose();
    } catch (err) {
      const detail = err instanceof ApiError ? err.detail : null;
      const shared =
        err instanceof ApiError &&
        err.status === 409 &&
        detail !== null &&
        typeof detail === "object" &&
        (detail as { code?: unknown }).code === "shared_folio" &&
        typeof (detail as { message?: unknown }).message === "string"
          ? (detail as { message: string }).message
          : null;
      if (shared) {
        setSharedFolio(shared);
        setFormErr(null);
        setManualShortfall(null);
      } else if (err instanceof ApiError && err.status === 409 && err.shortfalls.length > 0) {
        setManualShortfall({
          shortfalls: err.shortfalls,
          message: err.message,
        });
      } else {
        setFormErr(err instanceof Error ? err.message : "Failed to save event");
      }
    } finally {
      setBusy(false);
    }
  };

  const submitManual = async (e: React.FormEvent) => {
    e.preventDefault();
    setManualShortfall(null);
    setSharedFolio(null);
    await sendManual(buildManualPayload());
  };

  return (
    <RightPanel
      open={open}
      title="Add manual transaction or asset"
      subtitle="Adds a dated transaction you can edit or reverse later"
      onClose={onClose}
    >
      <form onSubmit={submitManual} className="space-y-3 text-[13px]">
        <div className="relative">
          <span className="text-[12px] font-semibold text-[var(--cv-ink-muted)]">
            Search NSE / AMFI catalog
          </span>
          <div className="relative mt-1">
            <Search className="w-3.5 h-3.5 text-[var(--cv-ink-muted)] absolute left-2.5 top-1/2 -translate-y-1/2" />
            <input
              ref={searchInputRef}
              type="search"
              value={searchQuery}
              onFocus={() => searchResults.length > 0 && setDropdownOpen(true)}
              onChange={(e) => {
                setSearchQuery(e.target.value);
                setManualShortfall(null);
              }}
              placeholder="Type stock, MF, ISIN, or ticker…"
              className="w-full pl-8 pr-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] text-[13px]"
            />
          </div>
          {dropdownOpen && searchResults.length > 0 && (
            <div className="absolute z-40 mt-1 w-full max-h-56 overflow-y-auto rounded-[8px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] shadow-[var(--cv-shadow-raised)] divide-y divide-[var(--cv-rule)]">
              {searchResults.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => {
                    setMForm((prev) => ({
                      ...prev,
                      kind: item.kind,
                      name: item.name,
                      isin: item.isin || "",
                      ticker: item.ticker || "",
                      price: item.latest_price || prev.price,
                      event_type: eventTypeForKind(item.kind, prev.event_type),
                    }));
                    setSearchQuery(item.name);
                    setDropdownOpen(false);
                  }}
                  className="w-full text-left px-3 py-2 hover:bg-[var(--cv-surface-sunken)] flex items-center justify-between gap-2"
                >
                  <div className="min-w-0">
                    <div className="font-semibold text-[12px] truncate">{item.name}</div>
                    <div className="font-mono-code text-[11px] text-[var(--cv-ink-muted)]">
                      {item.kind.toUpperCase()} · {item.isin || item.ticker || "—"}
                    </div>
                  </div>
                  {item.latest_price && (
                    <span className="font-mono-code text-[11px] text-[var(--cv-accent)] shrink-0">
                      {privacy ? "₹ •••••" : `₹${Number(item.latest_price).toFixed(2)}`}
                    </span>
                  )}
                </button>
              ))}
            </div>
          )}
        </div>

        <ManualEventFields
          pans={pans}
          accounts={accounts}
          mForm={mForm}
          setMForm={setMForm}
          customPanMode={customPanMode}
          setCustomPanMode={setCustomPanMode}
          computedAmount={computedAmount}
          privacy={privacy}
        />

        {manualShortfall && (
          <ShortfallNotice
            shortfalls={manualShortfall.shortfalls}
            message={manualShortfall.message}
            busy={busy}
            confirmLabel="Record anyway"
            onConfirm={() =>
              sendManual({ ...buildManualPayload(), confirm_shortfall: true })
            }
            onCancel={() => setManualShortfall(null)}
          />
        )}

        {sharedFolio && (
          <div
            role="alert"
            className="p-2.5 rounded-[6px] border border-[var(--cv-warning)] bg-[var(--cv-warning-soft)] text-[12px] space-y-2"
          >
            <div className="font-semibold text-[var(--cv-warning)]">{sharedFolio}</div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={busy}
                onClick={() =>
                  sendManual({ ...buildManualPayload(), confirm_shared_folio: true })
                }
                className="px-2.5 py-1 rounded-[5px] bg-[var(--cv-warning)] text-[var(--cv-warning-ink)] font-semibold disabled:opacity-50"
              >
                {busy ? "Saving…" : "Save in the joint folio"}
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => setSharedFolio(null)}
                className="px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface)]"
              >
                Cancel
              </button>
            </div>
          </div>
        )}

        {formErr && (
          <div className="p-2 rounded-[6px] border border-[var(--cv-error)] bg-[var(--cv-error-soft)] text-[var(--cv-error)] text-[12px]">
            {formErr}
          </div>
        )}

        <button
          type="submit"
          disabled={busy}
          className="w-full py-2 px-3 rounded-[6px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] font-semibold transition-colors"
        >
          {busy ? "Saving…" : "Save transaction"}
        </button>
      </form>
    </RightPanel>
  );
};
