import React, { useEffect, useMemo, useState } from "react";
import { apiJson } from "../../lib/api";
import { accountNameWithOwner } from "../../lib/pan";
import { makeSaveKey } from "../../lib/saveKey";
import {  labelCls, todayIstDate, type NpsAccount } from "./npsShared";
import { Button } from "../ui/Button";
import { Input, Select } from "../ui/Field";

export interface NpsContributionFormProps {
  accounts: NpsAccount[];
  onSaved: (message: string) => Promise<void>;
  onError: (message: string) => void;
}

const emptyContribution = () => ({
  account_id: "",
  scheme_code: "",
  pension_fund_manager: "",
  asset_class: "",
  name: "",
  trade_date: todayIstDate(),
  quantity: "",
  price: "",
  amount: "",
  fees: "0",
  employee_amount: "",
  employer_amount: "",
  voluntary_amount: "",
});

export const NpsContributionForm: React.FC<NpsContributionFormProps> = ({
  accounts,
  onSaved,
  onError,
}) => {
  const [form, setForm] = useState(emptyContribution);
  const [busy, setBusy] = useState(false);
  const [saveKey, setSaveKey] = useState(() => makeSaveKey());
  const selected = useMemo(
    () => accounts.find((a) => String(a.id) === form.account_id),
    [accounts, form.account_id]
  );
  useEffect(() => {
    if (!form.account_id && accounts.length > 0) {
      setForm((prev) => ({ ...prev, account_id: String(accounts[0].id) }));
    }
  }, [accounts, form.account_id]);
  return (
    <form
      onSubmit={async (e) => {
        e.preventDefault();
        if (!selected) return;
        const amt =
          form.amount.trim() ||
          (Number(form.quantity || "0") * Number(form.price || "0")).toFixed(2);
        const payload: Record<string, string> = {
          pan: selected.owner_pan,
          account_id: String(selected.id),
          scheme_code: form.scheme_code,
          pension_fund_manager: form.pension_fund_manager,
          asset_class: form.asset_class,
          trade_date: form.trade_date,
          quantity: form.quantity,
          price: form.price,
          amount: amt,
          fees: form.fees || "0",
          save_key: saveKey,
        };
        if (form.name.trim()) payload.name = form.name.trim();
        for (const key of ["employee_amount", "employer_amount", "voluntary_amount"] as const) {
          if (form[key].trim()) payload[key] = form[key].trim();
        }
        setBusy(true);
        try {
          await apiJson("/api/nps/contributions", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          await onSaved("Contribution recorded as a purchase with units.");
          setSaveKey(makeSaveKey());
          setForm((prev) => ({
            ...emptyContribution(),
            account_id: prev.account_id,
            scheme_code: prev.scheme_code,
            pension_fund_manager: prev.pension_fund_manager,
            asset_class: prev.asset_class,
          }));
        } catch (err) {
          onError(err instanceof Error ? err.message : "Could not record contribution");
        } finally {
          setBusy(false);
        }
      }}
      className="space-y-2"
    >
      {accounts.length === 0 && (
        <p className="text-xs text-warning">Add an NPS account first.</p>
      )}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
        <label className="block">
          <span className={labelCls}>NPS account</span>
          <Select
            required
            value={form.account_id}
            onChange={(e) => setForm({ ...form, account_id: e.target.value })}
            fieldSize="sm"
            className="mt-1 w-full"
          >
            {accounts.map((a) => (
              <option key={a.id} value={a.id}>
                {accountNameWithOwner(a.label, a.owner_pan)}
              </option>
            ))}
          </Select>
        </label>
        <label className="block">
          <span className={labelCls}>Scheme code</span>
          <Input
            required
            value={form.scheme_code}
            onChange={(e) => setForm({ ...form, scheme_code: e.target.value.toUpperCase() })}
            placeholder="e.g. SM001003"
            fieldSize="sm"
            mono className="mt-1 w-full"
          />
        </label>
        <label className="block">
          <span className={labelCls}>Pension fund manager</span>
          <Input
            required
            value={form.pension_fund_manager}
            onChange={(e) => setForm({ ...form, pension_fund_manager: e.target.value })}
            placeholder="e.g. SBI Pension Funds"
            fieldSize="sm"
            className="mt-1 w-full"
          />
        </label>
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-4 gap-2">
        <label className="block">
          <span className={labelCls}>Asset class</span>
          <Select
            value={form.asset_class}
            onChange={(e) => setForm({ ...form, asset_class: e.target.value })}
            fieldSize="sm"
            className="mt-1 w-full"
          >
            <option value="">Unknown</option>
            <option value="E">E · Equity</option>
            <option value="C">C · Corporate debt</option>
            <option value="G">G · Govt bonds</option>
            <option value="A">A · Alternative</option>
          </Select>
        </label>
        <label className="block">
          <span className={labelCls}>Scheme name (optional)</span>
          <Input
            value={form.name}
            onChange={(e) => setForm({ ...form, name: e.target.value })}
            placeholder="Built from manager, class and tier"
            fieldSize="sm"
            className="mt-1 w-full"
          />
        </label>
        <label className="block">
          <span className={labelCls}>Date</span>
          <Input
            required
            type="date"
            value={form.trade_date}
            onChange={(e) => setForm({ ...form, trade_date: e.target.value })}
            fieldSize="sm"
            className="mt-1 w-full"
          />
        </label>
        <label className="block">
          <span className={labelCls}>Units</span>
          <Input
            required
            inputMode="decimal"
            value={form.quantity}
            onChange={(e) => setForm({ ...form, quantity: e.target.value })}
            fieldSize="sm"
            className="mt-1 w-full"
          />
        </label>
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-4 gap-2">
        <label className="block">
          <span className={labelCls}>NAV per unit</span>
          <Input
            required
            inputMode="decimal"
            value={form.price}
            onChange={(e) => setForm({ ...form, price: e.target.value })}
            fieldSize="sm"
            className="mt-1 w-full"
          />
        </label>
        <label className="block">
          <span className={labelCls}>Total amount (₹, optional)</span>
          <Input
            inputMode="decimal"
            value={form.amount}
            onChange={(e) => setForm({ ...form, amount: e.target.value })}
            placeholder="Units × NAV"
            fieldSize="sm"
            className="mt-1 w-full"
          />
        </label>
        <label className="block">
          <span className={labelCls}>Employee share (₹)</span>
          <Input
            inputMode="decimal"
            value={form.employee_amount}
            onChange={(e) => setForm({ ...form, employee_amount: e.target.value })}
            placeholder="Optional"
            fieldSize="sm"
            className="mt-1 w-full"
          />
        </label>
        <label className="block">
          <span className={labelCls}>Employer share (₹)</span>
          <Input
            inputMode="decimal"
            value={form.employer_amount}
            onChange={(e) => setForm({ ...form, employer_amount: e.target.value })}
            placeholder="Optional"
            fieldSize="sm"
            className="mt-1 w-full"
          />
        </label>
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-4 gap-2 items-end">
        <label className="block sm:col-span-2">
          <span className={labelCls}>Voluntary share (₹)</span>
          <Input
            inputMode="decimal"
            value={form.voluntary_amount}
            onChange={(e) => setForm({ ...form, voluntary_amount: e.target.value })}
            placeholder="Optional"
            fieldSize="sm"
            className="mt-1 w-full"
          />
          <span className="block mt-1 text-xs text-ink-muted leading-snug">
            If any share is entered, employee, employer and voluntary must add up to the total.
          </span>
        </label>
        <Button
          type="submit"
          disabled={busy || accounts.length === 0}
          variant="primary"
          size="sm"
          className="sm:col-span-2"
        >
          Record NPS contribution
        </Button>
      </div>
    </form>
  );
};
