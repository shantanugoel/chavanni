import React, { useEffect, useMemo, useState } from "react";
import { apiJson, ApiError, type Shortfall } from "../../lib/api";
import { ShortfallNotice } from "../common/ShortfallNotice";
import { accountsForHolding, field, labelCls, todayIstDate, type NpsAccount, type NpsHolding } from "./npsShared";
import { accountNameWithOwner } from "../../lib/pan";

export interface NpsChargeFormProps {
  accounts: NpsAccount[];
  holdings: NpsHolding[];
  onSaved: (message: string) => Promise<void>;
  onError: (message: string) => void;
}

export const NpsChargeForm: React.FC<NpsChargeFormProps> = ({
  accounts,
  holdings,
  onSaved,
  onError,
}) => {
  const [form, setForm] = useState({
    account_id: "",
    instrument_id: "",
    trade_date: todayIstDate(),
    quantity: "",
  });
  const [busy, setBusy] = useState(false);
  const [shortfall, setShortfall] = useState<{
    shortfalls: Shortfall[];
    message: string;
  } | null>(null);
  const holding = useMemo(
    () => holdings.find((h) => String(h.instrument_id) === form.instrument_id),
    [holdings, form.instrument_id]
  );
  const selectedAccount = useMemo(() => {
    const matching = accountsForHolding(accounts, holding);
    return matching.find((a) => String(a.id) === form.account_id) || matching[0];
  }, [accounts, holding, form.account_id]);
  const submit = async (confirmShortfall: boolean) => {
    const matching = accountsForHolding(accounts, holding);
    const account = matching.find((a) => String(a.id) === form.account_id) || matching[0];
    if (!account) return;
    setBusy(true);
    try {
      await apiJson("/api/nps/charges", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          pan: account.owner_pan,
          account_id: String(account.id),
          instrument_id: Number(form.instrument_id),
          trade_date: form.trade_date,
          quantity: form.quantity,
          ...(confirmShortfall ? { confirm_shortfall: true } : {}),
        }),
      });
      setShortfall(null);
      await onSaved("Charge recorded. Units were cancelled with no taxable sale.");
      setForm((prev) => ({ ...prev, quantity: "" }));
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && err.shortfalls.length > 0) {
        setShortfall({ shortfalls: err.shortfalls, message: err.message });
      } else {
        onError(err instanceof Error ? err.message : "Could not record charge");
      }
    } finally {
      setBusy(false);
    }
  };
  useEffect(() => {
    if (!form.instrument_id && holdings.length > 0) {
      setForm((prev) => ({
        ...prev,
        instrument_id: String(holdings[0].instrument_id),
        account_id: prev.account_id || (accounts[0] ? String(accounts[0].id) : ""),
      }));
    }
  }, [accounts, holdings, form.instrument_id]);
  return (
    <form
      onSubmit={async (e) => {
        e.preventDefault();
        await submit(false);
      }}
      className="space-y-2"
    >
      {holdings.length === 0 && (
        <p className="text-[12px] text-[var(--cv-warning)]">
          Record a contribution first; a charge cancels existing units.
        </p>
      )}
      {shortfall && (
        <ShortfallNotice
          shortfalls={shortfall.shortfalls}
          message={shortfall.message}
          busy={busy}
          confirmLabel="Record anyway"
          onConfirm={async () => {
            await submit(true);
          }}
          onCancel={() => setShortfall(null)}
        />
      )}
      <div className="grid grid-cols-1 sm:grid-cols-4 gap-2 items-end">
        <label className="block sm:col-span-2">
          <span className={labelCls}>Scheme</span>
          <select
            required
            value={form.instrument_id}
            onChange={(e) => {
              const inst = e.target.value;
              const h = holdings.find((x) => String(x.instrument_id) === inst);
              const matching = accountsForHolding(accounts, h);
              setForm({
                ...form,
                instrument_id: inst,
                account_id: matching[0] ? String(matching[0].id) : form.account_id,
              });
            }}
            className={field}
          >
            <option value="">Select scheme…</option>
            {holdings.map((h) => (
              <option key={h.instrument_id} value={h.instrument_id}>
                {h.name} ({h.nps_details?.scheme_code})
              </option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className={labelCls}>Units cancelled</span>
          <input
            required
            inputMode="decimal"
            value={form.quantity}
            onChange={(e) => setForm({ ...form, quantity: e.target.value })}
            className={field}
          />
        </label>
        <div className="flex min-w-0 gap-2 items-end">
          <label className="block flex-1 min-w-0">
            <span className={labelCls}>Date</span>
            <input
              required
              type="date"
              value={form.trade_date}
              onChange={(e) => setForm({ ...form, trade_date: e.target.value })}
              className={field}
            />
          </label>
          <button
            type="submit"
            disabled={busy || holdings.length === 0}
            className="px-3 py-2 rounded-[6px] bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] text-[12.5px] font-semibold disabled:opacity-50"
          >
            Save
          </button>
        </div>
      </div>
      {selectedAccount && (
        <p className="text-[11px] text-[var(--cv-ink-muted)]">
          Account:{" "}
          <span className="font-semibold text-[var(--cv-ink)]">
            {accountNameWithOwner(selectedAccount.label, selectedAccount.owner_pan)}
          </span>
        </p>
      )}
      <p className="text-[11px] text-[var(--cv-ink-muted)]">
        A charge (for example, a scheme charge taken by cancelling units) removes units without
        recording a sale or a taxable gain, and keeps their cost on the remaining units.
      </p>
    </form>
  );
};
