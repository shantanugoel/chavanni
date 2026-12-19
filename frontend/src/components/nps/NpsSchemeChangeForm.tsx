import React, { useMemo, useState } from "react";
import { apiJson } from "../../lib/api";
import { maskPan } from "../../lib/pan";
import { accountsForHolding, field, labelCls, todayIstDate, type NpsAccount, type NpsHolding } from "./npsShared";

export interface NpsSchemeChangeFormProps {
  accounts: NpsAccount[];
  holdings: NpsHolding[];
  onSaved: (message: string) => Promise<void>;
  onError: (message: string) => void;
}

export const NpsSchemeChangeForm: React.FC<NpsSchemeChangeFormProps> = ({
  accounts,
  holdings,
  onSaved,
  onError,
}) => {
  const [form, setForm] = useState({
    account_id: "",
    from_instrument_id: "",
    trade_date: todayIstDate(),
    quantity: "",
    to_scheme_code: "",
    to_pension_fund_manager: "",
    to_asset_class: "",
    to_tier: "I",
    to_name: "",
  });
  const [busy, setBusy] = useState(false);
  const fromHolding = useMemo(
    () => holdings.find((h) => String(h.instrument_id) === form.from_instrument_id),
    [holdings, form.from_instrument_id]
  );
  const sourceTier = fromHolding?.nps_details?.tier || "I";
  const account = useMemo(
    () => accounts.find((a) => String(a.id) === form.account_id),
    [accounts, form.account_id]
  );
  const accountOptions = useMemo(() => {
    const matching = accountsForHolding(accounts, fromHolding);
    if (!fromHolding) return accounts;
    if (matching.length === 0) return accounts;
    return accounts.filter(
      (a) => matching.some((m) => m.id === a.id) || a.owner_pan === account?.owner_pan
    );
  }, [accounts, fromHolding, account]);
  return (
    <form
      onSubmit={async (e) => {
        e.preventDefault();
        if (!account) return;
        setBusy(true);
        try {
          await apiJson("/api/nps/scheme-changes", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              pan: account.owner_pan,
              account_id: String(account.id),
              from_instrument_id: Number(form.from_instrument_id),
              trade_date: form.trade_date,
              quantity: form.quantity,
              to_scheme_code: form.to_scheme_code,
              to_pension_fund_manager: form.to_pension_fund_manager,
              to_asset_class: form.to_asset_class,
              to_tier: form.to_tier,
              ...(form.to_name.trim() ? { to_name: form.to_name.trim() } : {}),
            }),
          });
          await onSaved(
            "Scheme change recorded as a move carrying cost; it is not a taxable sale."
          );
          setForm((prev) => ({
            ...prev,
            from_instrument_id: "",
            quantity: "",
            to_scheme_code: "",
            to_pension_fund_manager: "",
            to_asset_class: "",
            to_name: "",
          }));
        } catch (err) {
          onError(err instanceof Error ? err.message : "Could not record scheme change");
        } finally {
          setBusy(false);
        }
      }}
      className="space-y-2"
    >
      {holdings.length === 0 && (
        <p className="text-[12px] text-[var(--cv-warning)]">
          Record a contribution first; a scheme change moves existing units and carries their cost.
        </p>
      )}
      <div className="grid grid-cols-1 sm:grid-cols-4 gap-2">
        <label className="block">
          <span className={labelCls}>From scheme</span>
          <select
            required
            value={form.from_instrument_id}
            onChange={(e) => {
              const inst = e.target.value;
              const h = holdings.find((x) => String(x.instrument_id) === inst);
              const matching = accountsForHolding(accounts, h);
              setForm({
                ...form,
                from_instrument_id: inst,
                account_id: matching[0] ? String(matching[0].id) : form.account_id,
                to_tier: h?.nps_details?.tier || "I",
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
          <span className={labelCls}>NPS account</span>
          <select
            required
            value={form.account_id}
            onChange={(e) => setForm({ ...form, account_id: e.target.value })}
            className={field}
          >
            <option value="">Select account…</option>
            {accountOptions.map((a) => (
              <option key={a.id} value={a.id}>
                {a.label} · {maskPan(a.owner_pan)}
              </option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className={labelCls}>Units to move</span>
          <input
            required
            inputMode="decimal"
            value={form.quantity}
            onChange={(e) => setForm({ ...form, quantity: e.target.value })}
            className={field}
          />
        </label>
        <label className="block">
          <span className={labelCls}>Date</span>
          <input
            required
            type="date"
            value={form.trade_date}
            onChange={(e) => setForm({ ...form, trade_date: e.target.value })}
            className={field}
          />
        </label>
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-4 gap-2">
        <label className="block">
          <span className={labelCls}>To scheme code</span>
          <input
            required
            value={form.to_scheme_code}
            onChange={(e) => setForm({ ...form, to_scheme_code: e.target.value.toUpperCase() })}
            className={`${field} font-mono-code`}
          />
        </label>
        <label className="block">
          <span className={labelCls}>To pension fund manager</span>
          <input
            required
            value={form.to_pension_fund_manager}
            onChange={(e) => setForm({ ...form, to_pension_fund_manager: e.target.value })}
            className={field}
          />
        </label>
        <label className="block">
          <span className={labelCls}>To asset class</span>
          <select
            value={form.to_asset_class}
            onChange={(e) => setForm({ ...form, to_asset_class: e.target.value })}
            className={field}
          >
            <option value="">Unknown</option>
            <option value="E">E · Equity</option>
            <option value="C">C · Corporate debt</option>
            <option value="G">G · Govt bonds</option>
            <option value="A">A · Alternative</option>
          </select>
        </label>
        <label className="block">
          <span className={labelCls}>To tier</span>
          <select
            value={form.to_tier}
            onChange={(e) => setForm({ ...form, to_tier: e.target.value })}
            className={field}
          >
            <option value="I">Tier I (locked)</option>
            {sourceTier !== "I" && <option value="II">Tier II</option>}
          </select>
        </label>
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-4 gap-2 items-end">
        <label className="block">
          <span className={labelCls}>To scheme name (optional)</span>
          <input
            value={form.to_name}
            onChange={(e) => setForm({ ...form, to_name: e.target.value })}
            className={field}
          />
        </label>
        <button
          type="submit"
          disabled={busy || holdings.length === 0}
          className="px-3 py-2 rounded-[6px] bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] text-[12.5px] font-semibold disabled:opacity-50 sm:col-span-3"
        >
          Move units to the new scheme
        </button>
      </div>
      <p className="text-[11px] text-[var(--cv-ink-muted)]">
        A scheme change carries cost and purchase dates across schemes. It is never recorded as a
        sale. Only Tier II to Tier I and moves within a tier are allowed.
      </p>
    </form>
  );
};
