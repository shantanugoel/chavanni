import { Search } from "../ui/icons";
import React, { useEffect, useMemo, useRef, useState } from "react";
import type { components } from "../../api/schema";
import { ApiError, apiFetch, type Shortfall } from "../../lib/api";
import { todayIst } from "../../lib/istDate";
import { makeSaveKey } from "../../lib/saveKey";
import { ShortfallNotice } from "../common/ShortfallNotice";
import { RightPanel } from "../shell/RightPanel";
import { chosenAccountId, eventTypeForKind } from "../../lib/manualAccounts";
import {
  canRepeatMonthly,
  catalogSearchPlaceholder,
  INR_ONLY_KINDS,
  manualFieldPlan,
  manualPanelTitle,
  showsInstrumentIdentifiers,
  submittedPrice,
  submittedQuantity,
  supportsCatalogSearch,
} from "../../lib/manualEntry";
import { MAX_REPEATS, monthlyDates, monthOf } from "../../lib/monthly";
import { ManualEventFields, type ManualFormState } from "./ManualEventFields";
import { Button, Callout, Field, Input } from "../ui";
import { instrumentKindLabel } from "../../lib/labels";

type InstrumentSearchDto = components["schemas"]["InstrumentSearchDto"];
type PanDto = components["schemas"]["PanDto"];
type AccountDto = components["schemas"]["AccountDto"];

export interface ManualPrefill {
  kind: string;
  name: string;
  isin: string;
  ticker: string;
  price: string;
  currency?: string;
  /** The existing instrument this form was opened from, if any (#327). */
  instrumentId?: number;
  /** The kind of entry to start with. */
  eventType?: string;
  /** The account to start with. */
  account?: { id: number; pan: string };
  fixedDeposit?: { instrumentId: number; accountId: number; pan: string };
  /** A copy of an existing entry: its values fill the form. */
  duplicate?: Partial<ManualFormState>;
  /** Dates on which its account already has an entry of the same type. */
  takenDates?: string[];
  /** The page and holding to show again after the form closes. */
  returnTo?: { tab: "holdings" | "tax"; instrumentId: number };
}

export type ManualPayload = Record<string, string | boolean | number | string[]>;

interface TickerMatchNotice {
  message: string;
  matches: Array<{
    id: number;
    name: string;
    isin: string;
    ticker: string;
    exchange: string;
  }>;
}

function emptyForm(pan: string): ManualFormState {
  return {
    pan,
    kind: "equity",
    currency: "INR",
    name: "",
    ticker: "",
    isin: "",
    event_type: "BUY",
    trade_date: todayIst(),
    quantity: "1",
    price: "",
    amount: "",
    fees: "0",
    foreign_tax_withheld: "",
    dividend_tax_date: "",
    dividend_tax_country: "",
    rsu_tax_mode: "none",
    withheld_shares: "",
    employer_tax_inr_per_share: "",
    cover_sale_date: "",
    cover_sale_shares: "",
    cover_sale_price: "",
    cover_sale_fees: "0",
    employee_amount: "",
    employer_amount: "",
    taxable_corpus: "",
    account_id: "",
    account_external_id: "",
    fd_reference: "",
    fd_rate_pct: "",
    fd_maturity_date: "",
    repeat_until: "",
    skipped_months: [],
  };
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
    payload: ManualPayload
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
  const [tickerMatch, setTickerMatch] = useState<TickerMatchNotice | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<InstrumentSearchDto[]>([]);
  // The text that the catalogue has nothing for.
  const [nothingFor, setNothingFor] = useState("");
  const [dropdownOpen, setDropdownOpen] = useState(false);
  const [customPanMode, setCustomPanMode] = useState(false);
  const [saveKey, setSaveKey] = useState(() => makeSaveKey());
  const skipSearchForRef = useRef<string | null>(null);
  const kindInputRef = useRef<HTMLSelectElement | null>(null);
  const dateInputRef = useRef<HTMLInputElement | null>(null);
  // The key stays the same until a save is answered, also when fields change: after a lost answer
  // the first version may be saved already, and only the server can tell. Closing the form removes
  // it, so the next one starts with a new key.

  const [mForm, setMForm] = useState(() => emptyForm(pans[0]?.pan || ""));

  useEffect(() => {
    if (!mForm.pan && pans[0]?.pan) {
      setMForm((prev) => ({ ...prev, pan: pans[0].pan }));
    }
  }, [pans, mForm.pan]);

  useEffect(() => {
    if (open) {
      setFormErr(null);
      setManualShortfall(null);
      setSearchQuery("");
      setSearchResults([]);
      setDropdownOpen(false);
      skipSearchForRef.current = null;
      setCustomPanMode(pans.length === 0);
      if (prefill?.duplicate) {
        setMForm({ ...emptyForm(pans[0]?.pan || ""), ...prefill.duplicate });
      } else if (prefill) {
        setMForm((prev) => ({
          ...prev,
          kind: prefill.kind,
          currency: (prefill.currency || "INR").toUpperCase(),
          name: prefill.name,
          isin: prefill.isin,
          ticker: prefill.ticker,
          price: prefill.price,
          foreign_tax_withheld: "",
          dividend_tax_date: "",
          dividend_tax_country: "",
          rsu_tax_mode: "none",
          withheld_shares: "",
          employer_tax_inr_per_share: "",
          cover_sale_date: "",
          cover_sale_shares: "",
          cover_sale_price: "",
          cover_sale_fees: "0",
          event_type: eventTypeForKind(prefill.kind, prefill.eventType ?? "BUY"),
          fd_reference: "",
          fd_rate_pct: "",
          fd_maturity_date: "",
          ...(prefill.account
            ? { account_id: String(prefill.account.id), pan: prefill.account.pan }
            : { account_id: "" }),
          ...(prefill.fixedDeposit ? {
            account_id: String(prefill.fixedDeposit.accountId),
            pan: prefill.fixedDeposit.pan,
          } : {}),
        }));
      }
      const first = prefill?.duplicate ? dateInputRef : kindInputRef;
      setTimeout(() => first.current?.focus(), 50);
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

  useEffect(() => {
    if (!open || !supportsCatalogSearch(mForm.kind, mForm.currency)) {
      setSearchResults([]);
      setDropdownOpen(false);
      return;
    }
    const q = searchQuery.trim();
    if (!q || skipSearchForRef.current === q) {
      setSearchResults([]);
      return;
    }
    skipSearchForRef.current = null;
    let cancelled = false;
    const timer = setTimeout(async () => {
      try {
        const res = await apiFetch(
          `/api/instruments/search?q=${encodeURIComponent(q)}&kind=${encodeURIComponent(mForm.kind)}`
        );
        if (res.ok && !cancelled) {
          const rows = (await res.json()) as InstrumentSearchDto[];
          if (!cancelled) {
            setSearchResults(rows);
            setDropdownOpen(true);
            setNothingFor(rows.length === 0 ? q : "");
          }
        }
      } catch {
        // ignore transient search errors
      }
    }, 180);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [open, searchQuery, mForm.kind, mForm.currency]);

  const computedAmount = useMemo(() => {
    const q = Number(mForm.quantity || "0");
    const p = Number(mForm.price || "0");
    if (Number.isFinite(q) && Number.isFinite(p) && q > 0 && p > 0) {
      return q * p;
    }
    return null;
  }, [mForm.quantity, mForm.price]);

  // They say nothing once the entry is for something else.
  const original = prefill?.duplicate;
  const isLikeOriginal = (["account_id", "event_type", "kind", "name"] as const).every(
    (field) => original?.[field] === mForm[field]
  );
  const takenDates = isLikeOriginal ? prefill?.takenDates ?? [] : [];
  const monthly = canRepeatMonthly(mForm.kind, mForm.event_type)
    ? monthlyDates(mForm.trade_date, mForm.repeat_until)
    : [];
  const repeatDates = monthly.filter(
    (day) => !mForm.skipped_months.includes(monthOf(day)) && !takenDates.includes(day)
  );
  const tooManyDates = monthly.length > MAX_REPEATS;

  const buildManualPayload = () => {
    const plan = manualFieldPlan(mForm.kind, mForm.event_type);
    const quantity = submittedQuantity(plan, mForm.quantity);
    const price = submittedPrice(
      plan,
      mForm.kind,
      mForm.event_type,
      mForm.amount,
      mForm.price
    );
    let amt: string;
    if (plan.mode === "units") {
      const q = Number(mForm.quantity || "1");
      const p = Number(mForm.price || "0");
      // Custom assets name their amount explicitly; a blank amount is refused by the API with a
      // plain message instead of being filled in from a price.
      amt =
        mForm.kind === "custom"
          ? mForm.amount
          : mForm.amount ||
            (Number.isFinite(q) && Number.isFinite(p) ? (q * p).toFixed(2) : "0.00");
    } else {
      amt = mForm.amount;
    }
    const cleanCurrency = (mForm.currency || "INR").toUpperCase();
    const isRsuVest = mForm.event_type === "RSU_VEST";
    const payload: ManualPayload = isRsuVest
      ? {
          pan: mForm.pan,
          kind: mForm.kind,
          currency: cleanCurrency,
          event_type: mForm.event_type,
          trade_date: mForm.trade_date,
          name: mForm.name,
          vested_shares: mForm.quantity.trim(),
          price: mForm.price.trim(),
          fees: mForm.fees,
        }
      : {
          pan: mForm.pan,
          kind: mForm.kind,
          currency: cleanCurrency,
          event_type: mForm.event_type,
          trade_date: mForm.trade_date,
          name: mForm.name,
          quantity,
          price,
          amount: amt,
          fees: mForm.fees,
        };
    if (
      (isRsuVest || (mForm.event_type === "BUY" && cleanCurrency !== "INR")) &&
      mForm.employer_tax_inr_per_share.trim()
    ) {
      payload.employer_tax_inr_per_share = mForm.employer_tax_inr_per_share.trim();
    }
    if (isRsuVest) {
      if (mForm.rsu_tax_mode === "withheld" && mForm.withheld_shares.trim()) {
        payload.withheld_shares = mForm.withheld_shares.trim();
      }
      if (mForm.rsu_tax_mode === "sell_to_cover") {
        payload.cover_sale_date = (mForm.cover_sale_date || mForm.trade_date).trim();
        payload.cover_sale_shares = mForm.cover_sale_shares.trim();
        payload.cover_sale_price = mForm.cover_sale_price.trim();
        payload.cover_sale_fees = mForm.cover_sale_fees.trim() || "0";
      }
    }
    if (mForm.event_type === "DIVIDEND") {
      if (mForm.foreign_tax_withheld.trim()) {
        payload.foreign_tax_withheld = mForm.foreign_tax_withheld.trim();
      }
      if (mForm.dividend_tax_date.trim()) {
        payload.dividend_tax_date = mForm.dividend_tax_date.trim();
      }
      if (mForm.dividend_tax_country.trim()) {
        payload.dividend_tax_country = mForm.dividend_tax_country.trim();
      }
    }
    if (showsInstrumentIdentifiers(mForm.kind)) {
      payload.isin = mForm.isin;
      payload.ticker = mForm.ticker;
      // When opened from an existing holding, pin that holding unless the user edited its identity,
      // so adding a trade on a foreign share with an Indian-matching ticker never prompts for the
      // Indian company (#327).
      const prefillInstId = prefill?.instrumentId ?? prefill?.returnTo?.instrumentId;
      if (
        prefillInstId != null &&
        mForm.kind === prefill?.kind &&
        mForm.isin.trim().toUpperCase() === (prefill.isin || "").trim().toUpperCase() &&
        mForm.ticker.trim().toUpperCase() === (prefill.ticker || "").trim().toUpperCase() &&
        mForm.name.trim() === (prefill.name || "").trim()
      ) {
        payload.existing_instrument_id = prefillInstId;
      }
    } else {
      // EPF/PPF rows hidden in the form still carry trusted identifiers when opened from an
      // existing holding, so the backend reuses that holding instead of creating a duplicate.
      if (mForm.isin.trim()) payload.isin = mForm.isin;
      if (mForm.ticker.trim()) payload.ticker = mForm.ticker;
    }
    // The picked account counts; a name is sent only without one.
    const lockedDeposit = prefill?.fixedDeposit;
    const accountId = lockedDeposit ? String(lockedDeposit.accountId) : chosenAccountId(accounts, mForm);
    if (mForm.kind === "fixed_deposit") {
      if (lockedDeposit) {
        payload.fd_instrument_id = String(lockedDeposit.instrumentId);
      } else {
        if (mForm.fd_reference.trim()) payload.fd_reference = mForm.fd_reference;
        if (mForm.fd_rate_pct.trim()) payload.fd_rate_pct = mForm.fd_rate_pct;
        if (mForm.fd_maturity_date.trim()) payload.fd_maturity_date = mForm.fd_maturity_date;
      }
    }
    if (accountId) payload.account_id = accountId;
    else if (mForm.account_external_id.trim()) {
      payload.account_external_id = mForm.account_external_id;
    }
    if (mForm.kind === "epf" && mForm.event_type === "CONTRIBUTION") {
      payload.employee_amount = mForm.employee_amount;
      payload.employer_amount = mForm.employer_amount;
    }
    if (mForm.kind === "epf" && mForm.event_type === "OPENING_LOT") {
      payload.taxable_corpus = mForm.taxable_corpus;
    }
    if (repeatDates.length > 0) payload.more_dates = repeatDates;
    payload.save_key = saveKey;
    return payload;
  };

  const changeKind = (nextKind: string) => {
    setSearchQuery("");
    setSearchResults([]);
    setDropdownOpen(false);
    skipSearchForRef.current = null;
    setMForm((prev) => {
      const nextEvent = eventTypeForKind(nextKind, prev.event_type);
      const next = {
        ...prev,
        kind: nextKind,
        currency: INR_ONLY_KINDS.has(nextKind) ? "INR" : prev.currency,
        event_type: nextEvent,
        // Instrument details belong to the old kind; keeping them could resolve to the wrong
        // holding on the server or submit the old price under a new asset kind.
        name: "",
        isin: "",
        ticker: "",
        quantity: "1",
        price: "",
        amount: "",
        foreign_tax_withheld: "",
        dividend_tax_date: "",
        dividend_tax_country: "",
        employee_amount:
          nextKind === "epf" && nextEvent === "CONTRIBUTION" ? prev.employee_amount : "",
        employer_amount:
          nextKind === "epf" && nextEvent === "CONTRIBUTION" ? prev.employer_amount : "",
        fd_reference: "",
        fd_rate_pct: "",
        fd_maturity_date: "",
        taxable_corpus:
          nextKind === "epf" && nextEvent === "OPENING_LOT" ? prev.taxable_corpus : "",
      };
      if (!chosenAccountId(accounts, next)) next.account_id = "";
      return next;
    });
  };

  const sendManual = async (payload: ManualPayload) => {
    setBusy(true);
    setFormErr(null);
    try {
      const result = await onAddManualEvent(payload);
      setSaveKey(makeSaveKey());
      const accountLabel = result?.account_label?.trim();
      if (accountLabel) onSaved?.(`Saved in ${accountLabel}`);
      setManualShortfall(null);
      setSharedFolio(null);
      setTickerMatch(null);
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
        fd_reference: "",
        fd_rate_pct: "",
        fd_maturity_date: "",
        rsu_tax_mode: "none",
        withheld_shares: "",
        employer_tax_inr_per_share: "",
        cover_sale_date: "",
        cover_sale_shares: "",
        cover_sale_price: "",
        cover_sale_fees: "0",
        repeat_until: "",
        skipped_months: [],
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
      const tickerCollision =
        err instanceof ApiError &&
        err.status === 409 &&
        detail !== null &&
        typeof detail === "object" &&
        (detail as { code?: unknown }).code === "ticker_matches_indian_share" &&
        typeof (detail as { message?: unknown }).message === "string" &&
        Array.isArray((detail as { matches?: unknown }).matches)
          ? (detail as TickerMatchNotice)
          : null;
      if (shared) {
        setSharedFolio(shared);
        setTickerMatch(null);
        setFormErr(null);
        setManualShortfall(null);
      } else if (tickerCollision) {
        setTickerMatch(tickerCollision);
        setSharedFolio(null);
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
    setTickerMatch(null);
    await sendManual(buildManualPayload());
  };

  const searchSlot = supportsCatalogSearch(mForm.kind, mForm.currency) ? (
    <div className="relative">
      <Field label="Search NSE / AMFI catalog" optional description="Pick a result to fill in the details.">
        <Input
          type="search"
          value={searchQuery}
          onFocus={() => searchResults.length > 0 && setDropdownOpen(true)}
          onChange={(e) => {
            skipSearchForRef.current = null;
            setSearchQuery(e.target.value);
            setManualShortfall(null);
          }}
          placeholder={catalogSearchPlaceholder(mForm.kind)}
          icon={<Search />}
        />
      </Field>
      {nothingFor !== "" && nothingFor === searchQuery.trim() && (
        <p role="status" className="mt-1 text-sm text-ink-muted">
          Nothing found for &ldquo;{nothingFor}&rdquo;. You can type the details below.
        </p>
      )}
      {dropdownOpen && searchResults.length > 0 && (
        <div className="absolute z-(--z-lifted) mt-1 w-full max-h-56 overflow-y-auto rounded-popup border border-rule-strong bg-surface-raised shadow-raised divide-y divide-rule">
          {searchResults.map((item) => {
            const itemCcy = (item.currency || "INR").toUpperCase();
            const itemSym = itemCcy === "USD" ? "$" : itemCcy === "INR" ? "₹" : `${itemCcy} `;
            return (
            <button
              key={item.id}
              type="button"
              onClick={() => {
                skipSearchForRef.current = item.name;
                setSearchQuery(item.name);
                setDropdownOpen(false);
                setSearchResults([]);
                setMForm((prev) => {
                  const next = {
                    ...prev,
                    kind: item.kind,
                    currency: itemCcy,
                    name: item.name,
                    isin: item.isin || "",
                    ticker: item.ticker || "",
                    price: item.latest_price || "",
                    amount: "",
                    event_type:
                      item.kind === prev.kind
                        ? prev.event_type
                        : eventTypeForKind(item.kind, prev.event_type),
                  };
                  if (!chosenAccountId(accounts, next)) next.account_id = "";
                  return next;
                });
              }}
              className="w-full text-left px-3 py-2 hover:bg-surface-hover flex items-center justify-between gap-2"
            >
              <div className="min-w-0">
                <div className="font-semibold text-sm truncate">{item.name}</div>
                <div className="font-mono-code text-xs text-ink-muted">
                  {instrumentKindLabel(item.kind)} · {item.isin || item.ticker || "—"}
                  {itemCcy !== "INR" ? ` · ${itemCcy}` : ""}
                </div>
              </div>
              {item.latest_price && (
                <span className="font-mono-figure text-xs text-accent shrink-0">
                  {privacy ? `${itemSym} •••••` : `${itemSym}${Number(item.latest_price).toFixed(2)}`}
                </span>
              )}
            </button>
            );
          })}
        </div>
      )}
    </div>
  ) : null;

  return (
    <RightPanel
      open={open}
      title={manualPanelTitle(!!prefill?.duplicate)}
      subtitle={
        prefill?.duplicate
          ? "Check the date and fill in what changed"
          : "Adds a dated transaction you can edit or reverse later"
      }
      onClose={onClose}
    >
      <form onSubmit={submitManual} className="space-y-5 text-base">
        <ManualEventFields
          pans={pans}
          accounts={accounts}
          mForm={mForm}
          lockedDeposit={!!prefill?.fixedDeposit}
          lockedCurrency={Boolean(
            prefill?.instrumentId != null || prefill?.duplicate != null || prefill?.fixedDeposit
          )}
          setMForm={setMForm}
          customPanMode={customPanMode}
          setCustomPanMode={setCustomPanMode}
          computedAmount={computedAmount}
          privacy={privacy}
          searchSlot={searchSlot}
          onKindChange={changeKind}
          kindInputRef={kindInputRef}
          dateInputRef={dateInputRef}
          repeatDates={repeatDates}
          takenDates={[mForm.trade_date, ...monthly].filter((day) => takenDates.includes(day))}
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

        {tickerMatch && (
          <div role="alert">
            <Callout tone="warning" title={tickerMatch.message}>
              <div className="mt-2 flex flex-wrap items-center gap-2">
                {tickerMatch.matches.slice(0, 3).map((m) => (
                  <Button
                    key={m.id}
                    size="sm"
                    variant="primary"
                    disabled={busy}
                    onClick={() =>
                      sendManual({
                        ...buildManualPayload(),
                        existing_instrument_id: m.id,
                        isin: m.isin,
                        name: m.name,
                      })
                    }
                  >
                    {busy ? "Saving…" : `Use ${m.name}`}
                  </Button>
                ))}
                <Button
                  size="sm"
                  disabled={busy}
                  onClick={() =>
                    sendManual({
                      ...buildManualPayload(),
                      confirm_different_instrument: true,
                    })
                  }
                >
                  {busy ? "Saving…" : "Save as a different share"}
                </Button>
                <Button size="sm" disabled={busy} onClick={() => setTickerMatch(null)}>
                  Cancel
                </Button>
              </div>
            </Callout>
          </div>
        )}

        {sharedFolio && (
          <div role="alert">
            <Callout tone="warning" title={sharedFolio}>
              <div className="mt-1.5 flex items-center gap-2">
                <Button
                  size="sm"
                  disabled={busy}
                  onClick={() =>
                    sendManual({ ...buildManualPayload(), confirm_shared_folio: true })
                  }
                >
                  {busy ? "Saving…" : "Save in the joint folio"}
                </Button>
                <Button size="sm" disabled={busy} onClick={() => setSharedFolio(null)}>
                  Cancel
                </Button>
              </div>
            </Callout>
          </div>
        )}

        <div className="sticky -bottom-4 -mx-4 -mb-4 space-y-3 border-t border-rule bg-surface-raised px-4 py-3">
          {formErr && <Callout tone="error">{formErr}</Callout>}
          {tooManyDates && (
            <Callout tone="warning">
              Up to 10 years can be added at once. Pick an earlier date to repeat until.
            </Callout>
          )}
          <Button
            type="submit"
            variant="primary"
            disabled={busy || tooManyDates}
            className="w-full"
          >
            {busy
              ? "Saving…"
              : repeatDates.length > 0
                ? `Save ${repeatDates.length + 1} transactions`
                : "Save transaction"}
          </Button>
        </div>
      </form>
    </RightPanel>
  );
};
