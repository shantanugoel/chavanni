import { ChevronDown, ChevronUp, Lock, Plus } from "lucide-react";
import React, { useCallback, useEffect, useMemo, useState } from "react";
import type { components } from "../../api/schema";
import { apiJson } from "../../lib/api";
import { maskPan, panOptionLabel } from "../../lib/pan";
import { Money, ReturnBadge } from "../money/Money";

type MetaResponse = components["schemas"]["MetaResponse"];
type NpsSummaryResponse = components["schemas"]["NpsSummaryResponse"];

export interface NpsPanelProps {
  privacy: boolean;
  selectedPan?: string;
  onChanged?: () => Promise<void> | void;
}

const todayIstDate = () => {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(new Date());
  const get = (t: string) => parts.find((p) => p.type === t)?.value ?? "";
  return `${get("year")}-${get("month")}-${get("day")}`;
};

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

const field =
  "mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[12.5px]";
const labelCls = "text-[11.5px] font-semibold text-[var(--cv-ink-muted)]";

const NpsPanel: React.FC<NpsPanelProps> = ({ privacy, selectedPan, onChanged }) => {
  const [open, setOpen] = useState(false);
  const [formTab, setFormTab] = useState<"account" | "contribution" | "change" | "charge" | "nav">("account");
  const [meta, setMeta] = useState<MetaResponse | null>(null);
  const [summary, setSummary] = useState<NpsSummaryResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [accountForm, setAccountForm] = useState({ pan: "", pran: "", tier: "I" });
  const [contribForm, setContribForm] = useState(emptyContribution);
  const [changeForm, setChangeForm] = useState({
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
  const [chargeForm, setChargeForm] = useState({
    account_id: "",
    instrument_id: "",
    trade_date: todayIstDate(),
    quantity: "",
  });
  const [navForm, setNavForm] = useState({ instrument_id: "", as_of: todayIstDate(), price: "" });

  const panForScope = useCallback(
    (m: MetaResponse | null, scope?: string) => {
      if (!m) return "";
      const selected = scope
        ? m.pans.find((p) => p.pan_id === scope)
        : m.pans.find((p) => p.is_primary) || m.pans[0];
      return selected?.pan || "";
    },
    []
  );

  const load = useCallback(async () => {
    try {
      const qs = selectedPan ? `?pan_id=${encodeURIComponent(selectedPan)}` : "";
      const [m, s] = await Promise.all([
        apiJson<MetaResponse>("/api/meta"),
        apiJson<NpsSummaryResponse>(`/api/nps/summary${qs}`),
      ]);
      setMeta(m);
      setSummary(s);
      setAccountForm((prev) => ({ ...prev, pan: prev.pan || panForScope(m, selectedPan) }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load NPS data");
    }
  }, [selectedPan, panForScope]);

  useEffect(() => {
    void load();
  }, [load]);

  const pans = meta?.pans ?? [];
  const accounts = summary?.accounts ?? [];
  const holdings = summary?.holdings ?? [];
  const events = summary?.events ?? [];

  useEffect(() => {
    if (!accountForm.pan && pans.length > 0) {
      setAccountForm((prev) => ({ ...prev, pan: panForScope(meta, selectedPan) }));
    }
  }, [meta, pans.length, selectedPan, panForScope, accountForm.pan]);

  useEffect(() => {
    if (!contribForm.account_id && accounts.length > 0) {
      setContribForm((prev) => ({ ...prev, account_id: String(accounts[0].id) }));
    }
    if (!navForm.instrument_id && holdings.length > 0) {
      setNavForm((prev) => ({ ...prev, instrument_id: String(holdings[0].instrument_id) }));
    }
    if (!chargeForm.instrument_id && holdings.length > 0) {
      setChargeForm((prev) => ({
        ...prev,
        instrument_id: String(holdings[0].instrument_id),
        account_id: prev.account_id || (accounts[0] ? String(accounts[0].id) : ""),
      }));
    }
  }, [
    accounts,
    holdings,
    contribForm.account_id,
    navForm.instrument_id,
    chargeForm.instrument_id,
  ]);

  const selectedAccount = useMemo(
    () => accounts.find((a) => String(a.id) === contribForm.account_id),
    [accounts, contribForm.account_id]
  );
  const changeAccount = useMemo(
    () => accounts.find((a) => String(a.id) === changeForm.account_id),
    [accounts, changeForm.account_id]
  );
  const fromHolding = useMemo(
    () => holdings.find((h) => String(h.instrument_id) === changeForm.from_instrument_id),
    [holdings, changeForm.from_instrument_id]
  );
  const accountsForHolding = (h: (typeof holdings)[number] | undefined) =>
    !h
      ? []
      : accounts.filter(
          (a) =>
            (h.owner_pans ?? []).includes(a.owner_pan) &&
            (!h.nps_details?.tier || a.tier === h.nps_details.tier)
        );

  const refresh = async () => {
    await onChanged?.();
    await load();
  };

  const submitAccount = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiJson<{ id: number }>("/api/nps/accounts", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(accountForm),
      });
      setContribForm((prev) => ({ ...prev, account_id: String(res.id) }));
      setAccountForm((prev) => ({ ...prev, pran: "" }));
      await refresh();
      setNotice("NPS account saved. A PRAN has one account per tier.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not add NPS account");
    } finally {
      setBusy(false);
    }
  };

  const submitContribution = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedAccount) return;
    const amt =
      contribForm.amount.trim() ||
      (Number(contribForm.quantity || "0") * Number(contribForm.price || "0")).toFixed(2);
    const payload: Record<string, string> = {
      pan: selectedAccount.owner_pan,
      account_id: String(selectedAccount.id),
      scheme_code: contribForm.scheme_code,
      pension_fund_manager: contribForm.pension_fund_manager,
      asset_class: contribForm.asset_class,
      trade_date: contribForm.trade_date,
      quantity: contribForm.quantity,
      price: contribForm.price,
      amount: amt,
      fees: contribForm.fees || "0",
    };
    if (contribForm.name.trim()) payload.name = contribForm.name.trim();
    for (const key of ["employee_amount", "employer_amount", "voluntary_amount"] as const) {
      if (contribForm[key].trim()) payload[key] = contribForm[key].trim();
    }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await apiJson("/api/nps/contributions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      await refresh();
      setNotice("Contribution recorded as a purchase with units.");
      setContribForm((prev) => ({
        ...emptyContribution(),
        account_id: prev.account_id,
        scheme_code: prev.scheme_code,
        pension_fund_manager: prev.pension_fund_manager,
        asset_class: prev.asset_class,
      }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not record contribution");
    } finally {
      setBusy(false);
    }
  };

  const submitChange = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!changeAccount) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await apiJson("/api/nps/scheme-changes", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          pan: changeAccount.owner_pan,
          account_id: String(changeAccount.id),
          from_instrument_id: Number(changeForm.from_instrument_id),
          trade_date: changeForm.trade_date,
          quantity: changeForm.quantity,
          to_scheme_code: changeForm.to_scheme_code,
          to_pension_fund_manager: changeForm.to_pension_fund_manager,
          to_asset_class: changeForm.to_asset_class,
          to_tier: changeForm.to_tier,
          ...(changeForm.to_name.trim() ? { to_name: changeForm.to_name.trim() } : {}),
        }),
      });
      await refresh();
      setNotice("Scheme change recorded as a move carrying cost; it is not a taxable sale.");
      setChangeForm((prev) => ({
        ...prev,
        from_instrument_id: "",
        quantity: "",
        to_scheme_code: "",
        to_pension_fund_manager: "",
        to_asset_class: "",
        to_name: "",
      }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not record scheme change");
    } finally {
      setBusy(false);
    }
  };

  const submitCharge = async (e: React.FormEvent) => {
    e.preventDefault();
    const chargeHolding = holdings.find(
      (h) => String(h.instrument_id) === chargeForm.instrument_id
    );
    const matching = accountsForHolding(chargeHolding);
    const chargeAccount =
      matching.find((a) => String(a.id) === chargeForm.account_id) || matching[0];
    if (!chargeAccount) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await apiJson("/api/nps/charges", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          pan: chargeAccount.owner_pan,
          account_id: String(chargeAccount.id),
          instrument_id: Number(chargeForm.instrument_id),
          trade_date: chargeForm.trade_date,
          quantity: chargeForm.quantity,
        }),
      });
      await refresh();
      setNotice("Charge recorded. Units were cancelled with no taxable sale.");
      setChargeForm((prev) => ({ ...prev, quantity: "" }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not record charge");
    } finally {
      setBusy(false);
    }
  };

  const submitNav = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!navForm.instrument_id) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await apiJson(`/api/nps/schemes/${navForm.instrument_id}/nav`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ as_of: navForm.as_of, price: navForm.price }),
      });
      await refresh();
      setNotice("NAV saved.");
      setNavForm((prev) => ({ ...prev, price: "" }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save NAV");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="cv-card p-3.5 sm:p-4 space-y-3" aria-label="NPS holdings">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h2 className="text-[14px] font-semibold flex items-center gap-2">
            NPS (National Pension System)
            <span className="px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-rule)] bg-[var(--cv-surface-sunken)] text-[10px] font-semibold text-[var(--cv-ink-muted)]">
              {holdings.length} scheme{holdings.length === 1 ? "" : "s"}
            </span>
          </h2>
          <p className="text-[11.5px] text-[var(--cv-ink-muted)] leading-snug mt-0.5">
            {summary?.tax_note || "NPS tax isn't supported yet"}. Tier I is locked.
          </p>
        </div>
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] text-[12px] font-semibold hover:border-[var(--cv-accent)]"
          aria-expanded={open}
        >
          {open ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
          <span>Add or manage NPS</span>
        </button>
      </div>

      {accounts.length > 0 && (
        <div className="flex flex-wrap gap-2 text-[11.5px]">
          {accounts.map((a) => (
            <span
              key={a.id}
              className="inline-flex items-center gap-1.5 px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-sunken)]"
            >
              <span className="font-semibold">{a.label}</span>
              <span className="text-[var(--cv-ink-muted)]">{maskPan(a.owner_pan)}</span>
              {a.locked && (
                <span className="inline-flex items-center gap-0.5 px-1 py-0.5 rounded-[3px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] text-[10px] font-semibold text-[var(--cv-ink-muted)]">
                  <Lock className="w-2.5 h-2.5" aria-hidden /> Locked
                </span>
              )}
            </span>
          ))}
        </div>
      )}

      {holdings.length > 0 && (
        <div className="border border-[var(--cv-rule)] rounded-[6px] overflow-x-auto">
          <table className="cv-ledger-table cv-ledger-table-compact text-[12px]">
            <thead>
              <tr>
                <th>Scheme</th>
                <th>Tier</th>
                <th className="num">Units</th>
                <th className="num">Cost</th>
                <th className="num">NAV</th>
                <th className="num">Value</th>
                <th className="num">XIRR</th>
              </tr>
            </thead>
            <tbody>
              {holdings.map((h) => (
                <tr key={h.instrument_id}>
                  <td className="min-w-[180px]">
                    <div className="font-semibold">{h.name}</div>
                    <div className="font-mono-code text-[10.5px] text-[var(--cv-ink-muted)]">
                      {h.nps_details?.scheme_code || h.ticker || "—"} ·{" "}
                      {h.nps_details?.pension_fund_manager || h.amc || "—"}
                      {h.nps_details?.asset_class ? ` · Scheme ${h.nps_details.asset_class}` : ""}
                    </div>
                    {h.nps_details?.tax_note && (
                      <div className="text-[10.5px] text-[var(--cv-warning)]">
                        {h.nps_details.tax_note}
                      </div>
                    )}
                  </td>
                  <td>
                    <span className="inline-flex items-center gap-1 text-[11px]">
                      Tier {h.nps_details?.tier || "—"}
                      {h.nps_details?.locked && (
                        <span className="inline-flex items-center gap-0.5 px-1 py-0.5 rounded-[3px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-sunken)] text-[10px] font-semibold">
                          <Lock className="w-2.5 h-2.5" aria-hidden /> Locked
                        </span>
                      )}
                    </span>
                  </td>
                  <td className="num">{Number(h.units).toFixed(3)}</td>
                  <td className="num">
                    <Money value={h.cost_basis} privacy={privacy} decimals={2} />
                  </td>
                  <td className="num">
                    <Money value={h.latest_price} privacy={privacy} decimals={4} />
                    {h.price_date && (
                      <div className="text-[10px] text-[var(--cv-ink-muted)]">{h.price_date}</div>
                    )}
                  </td>
                  <td className="num font-semibold">
                    <Money value={h.market_value} privacy={privacy} decimals={2} />
                  </td>
                  <td className="num">
                    <ReturnBadge
                      kind="XIRR"
                      ratePct={h.xirr_pct}
                      annualised={h.xirr_annualised}
                      leftOutNote={h.xirr_note}
                      compact
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {events.length > 0 && (
        <div className="text-[11.5px] text-[var(--cv-ink-muted)]">
          <span className="font-semibold text-[var(--cv-ink)]">Recent NPS activity: </span>
          {events.slice(0, 5).map((ev) => (
            <span key={ev.id} className="inline-block mr-3">
              {ev.trade_date} · {ev.event_type} · {ev.instrument_name} ·{" "}
              {Number(ev.quantity).toLocaleString("en-IN", { maximumFractionDigits: 3 })} units ·{" "}
              <Money value={ev.amount} privacy={privacy} decimals={2} />
              {ev.voluntary_amount ? (
                <>
                  {" "}· voluntary{" "}
                  <Money value={ev.voluntary_amount} privacy={privacy} decimals={2} />
                </>
              ) : (
                ""
              )}
              {ev.nps_scheme_change ? " · scheme change" : ""}
              {ev.nps_charge ? " · charge (units cancelled)" : ""}
            </span>
          ))}
        </div>
      )}

      {open && (
        <div className="space-y-3 border-t border-[var(--cv-rule)] pt-3">
          <div className="flex flex-wrap items-center gap-1 border border-[var(--cv-rule)] rounded-[8px] bg-[var(--cv-surface-raised)] p-1 text-[12px] w-fit">
            {(
              [
                ["account", "Add account"],
                ["contribution", "Contribution"],
                ["change", "Scheme change"],
                ["charge", "Charge"],
                ["nav", "Enter NAV"],
              ] as const
            ).map(([id, text]) => (
              <button
                key={id}
                type="button"
                onClick={() => setFormTab(id)}
                className={`px-2.5 py-1 rounded-[6px] ${
                  formTab === id
                    ? "bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold"
                    : "text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
                }`}
              >
                {text}
              </button>
            ))}
          </div>

          {error && (
            <div
              role="alert"
              className="p-2 rounded-[6px] border border-[var(--cv-error)] bg-[var(--cv-error-soft)] text-[var(--cv-error)] text-[12px]"
            >
              {error}
            </div>
          )}
          {notice && (
            <div className="p-2 rounded-[6px] border border-[var(--cv-gain)]/50 bg-[var(--cv-gain-soft)] text-[12px]">
              {notice}
            </div>
          )}

          {formTab === "account" && (
            <form onSubmit={submitAccount} className="grid grid-cols-1 sm:grid-cols-4 gap-2 items-end">
              <label className="block">
                <span className={labelCls}>Owner PAN</span>
                <select
                  required
                  value={accountForm.pan}
                  onChange={(e) => setAccountForm({ ...accountForm, pan: e.target.value })}
                  className={field}
                >
                  <option value="">Select PAN…</option>
                  {pans.map((p) => (
                    <option key={p.pan} value={p.pan}>
                      {panOptionLabel(p)}
                    </option>
                  ))}
                </select>
              </label>
              <label className="block">
                <span className={labelCls}>PRAN (12 characters)</span>
                <input
                  required
                  value={accountForm.pran}
                  onChange={(e) =>
                    setAccountForm({ ...accountForm, pran: e.target.value.toUpperCase() })
                  }
                  placeholder="12-digit PRAN"
                  autoComplete="off"
                  className={`${field} font-mono-code`}
                />
              </label>
              <label className="block">
                <span className={labelCls}>Tier</span>
                <select
                  value={accountForm.tier}
                  onChange={(e) => setAccountForm({ ...accountForm, tier: e.target.value })}
                  className={field}
                >
                  <option value="I">Tier I (locked)</option>
                  <option value="II">Tier II</option>
                </select>
              </label>
              <button
                type="submit"
                disabled={busy}
                className="px-3 py-2 rounded-[6px] bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] text-[12.5px] font-semibold disabled:opacity-50 inline-flex items-center justify-center gap-1.5"
              >
                <Plus className="w-3.5 h-3.5" /> Save NPS account
              </button>
            </form>
          )}

          {formTab === "contribution" && (
            <form onSubmit={submitContribution} className="space-y-2">
              {accounts.length === 0 && (
                <p className="text-[12px] text-[var(--cv-warning)]">Add an NPS account first.</p>
              )}
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                <label className="block">
                  <span className={labelCls}>NPS account</span>
                  <select
                    required
                    value={contribForm.account_id}
                    onChange={(e) =>
                      setContribForm({ ...contribForm, account_id: e.target.value })
                    }
                    className={field}
                  >
                    {accounts.map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.label} · {maskPan(a.owner_pan)}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="block">
                  <span className={labelCls}>Scheme code</span>
                  <input
                    required
                    value={contribForm.scheme_code}
                    onChange={(e) =>
                      setContribForm({ ...contribForm, scheme_code: e.target.value.toUpperCase() })
                    }
                    placeholder="e.g. SM001003"
                    className={`${field} font-mono-code`}
                  />
                </label>
                <label className="block">
                  <span className={labelCls}>Pension fund manager</span>
                  <input
                    required
                    value={contribForm.pension_fund_manager}
                    onChange={(e) =>
                      setContribForm({ ...contribForm, pension_fund_manager: e.target.value })
                    }
                    placeholder="e.g. SBI Pension Funds"
                    className={field}
                  />
                </label>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-4 gap-2">
                <label className="block">
                  <span className={labelCls}>Asset class</span>
                  <select
                    value={contribForm.asset_class}
                    onChange={(e) =>
                      setContribForm({ ...contribForm, asset_class: e.target.value })
                    }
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
                  <span className={labelCls}>Scheme name (optional)</span>
                  <input
                    value={contribForm.name}
                    onChange={(e) => setContribForm({ ...contribForm, name: e.target.value })}
                    placeholder="Built from manager, class and tier"
                    className={field}
                  />
                </label>
                <label className="block">
                  <span className={labelCls}>Date</span>
                  <input
                    required
                    type="date"
                    value={contribForm.trade_date}
                    onChange={(e) =>
                      setContribForm({ ...contribForm, trade_date: e.target.value })
                    }
                    className={field}
                  />
                </label>
                <label className="block">
                  <span className={labelCls}>Units</span>
                  <input
                    required
                    inputMode="decimal"
                    value={contribForm.quantity}
                    onChange={(e) => setContribForm({ ...contribForm, quantity: e.target.value })}
                    className={field}
                  />
                </label>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-4 gap-2">
                <label className="block">
                  <span className={labelCls}>NAV per unit</span>
                  <input
                    required
                    inputMode="decimal"
                    value={contribForm.price}
                    onChange={(e) => setContribForm({ ...contribForm, price: e.target.value })}
                    className={field}
                  />
                </label>
                <label className="block">
                  <span className={labelCls}>Total amount (₹, optional)</span>
                  <input
                    inputMode="decimal"
                    value={contribForm.amount}
                    onChange={(e) => setContribForm({ ...contribForm, amount: e.target.value })}
                    placeholder="Units × NAV"
                    className={field}
                  />
                </label>
                <label className="block">
                  <span className={labelCls}>Employee share (₹)</span>
                  <input
                    inputMode="decimal"
                    value={contribForm.employee_amount}
                    onChange={(e) =>
                      setContribForm({ ...contribForm, employee_amount: e.target.value })
                    }
                    placeholder="Optional"
                    className={field}
                  />
                </label>
                <label className="block">
                  <span className={labelCls}>Employer share (₹)</span>
                  <input
                    inputMode="decimal"
                    value={contribForm.employer_amount}
                    onChange={(e) =>
                      setContribForm({ ...contribForm, employer_amount: e.target.value })
                    }
                    placeholder="Optional"
                    className={field}
                  />
                </label>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-4 gap-2 items-end">
                <label className="block">
                  <span className={labelCls}>Voluntary share (₹)</span>
                  <input
                    inputMode="decimal"
                    value={contribForm.voluntary_amount}
                    onChange={(e) =>
                      setContribForm({ ...contribForm, voluntary_amount: e.target.value })
                    }
                    placeholder="Optional; if any share is entered, all three add to the total"
                    className={field}
                  />
                </label>
                <button
                  type="submit"
                  disabled={busy || accounts.length === 0}
                  className="px-3 py-2 rounded-[6px] bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] text-[12.5px] font-semibold disabled:opacity-50 sm:col-span-3"
                >
                  Record NPS contribution
                </button>
              </div>
            </form>
          )}

          {formTab === "change" && (
            <form onSubmit={submitChange} className="space-y-2">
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
                    value={changeForm.from_instrument_id}
                    onChange={(e) => {
                      const inst = e.target.value;
                      const h = holdings.find((x) => String(x.instrument_id) === inst);
                      const matching = accountsForHolding(h);
                      setChangeForm({
                        ...changeForm,
                        from_instrument_id: inst,
                        account_id: matching[0] ? String(matching[0].id) : changeForm.account_id,
                        to_tier: h?.nps_details?.tier || changeForm.to_tier,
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
                    value={changeForm.account_id}
                    onChange={(e) => setChangeForm({ ...changeForm, account_id: e.target.value })}
                    className={field}
                  >
                    <option value="">Select account…</option>
                    {(() => {
                      const matching = accountsForHolding(fromHolding);
                      const options = fromHolding
                        ? matching.length > 0
                          ? accounts.filter(
                              (a) =>
                                matching.some((m) => m.id === a.id) ||
                                a.owner_pan === changeAccount?.owner_pan
                            )
                          : accounts
                        : accounts;
                      return options.map((a) => (
                        <option key={a.id} value={a.id}>
                          {a.label} · {maskPan(a.owner_pan)}
                        </option>
                      ));
                    })()}
                  </select>
                </label>
                <label className="block">
                  <span className={labelCls}>Units to move</span>
                  <input
                    required
                    inputMode="decimal"
                    value={changeForm.quantity}
                    onChange={(e) => setChangeForm({ ...changeForm, quantity: e.target.value })}
                    className={field}
                  />
                </label>
                <label className="block">
                  <span className={labelCls}>Date</span>
                  <input
                    required
                    type="date"
                    value={changeForm.trade_date}
                    onChange={(e) => setChangeForm({ ...changeForm, trade_date: e.target.value })}
                    className={field}
                  />
                </label>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-4 gap-2">
                <label className="block">
                  <span className={labelCls}>To scheme code</span>
                  <input
                    required
                    value={changeForm.to_scheme_code}
                    onChange={(e) =>
                      setChangeForm({ ...changeForm, to_scheme_code: e.target.value.toUpperCase() })
                    }
                    className={`${field} font-mono-code`}
                  />
                </label>
                <label className="block">
                  <span className={labelCls}>To pension fund manager</span>
                  <input
                    required
                    value={changeForm.to_pension_fund_manager}
                    onChange={(e) =>
                      setChangeForm({ ...changeForm, to_pension_fund_manager: e.target.value })
                    }
                    className={field}
                  />
                </label>
                <label className="block">
                  <span className={labelCls}>To asset class</span>
                  <select
                    value={changeForm.to_asset_class}
                    onChange={(e) =>
                      setChangeForm({ ...changeForm, to_asset_class: e.target.value })
                    }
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
                    value={changeForm.to_tier}
                    onChange={(e) => setChangeForm({ ...changeForm, to_tier: e.target.value })}
                    className={field}
                  >
                    <option value="I">Tier I (locked)</option>
                    <option value="II">Tier II</option>
                  </select>
                </label>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-4 gap-2 items-end">
                <label className="block sm:col-span-1">
                  <span className={labelCls}>To scheme name (optional)</span>
                  <input
                    value={changeForm.to_name}
                    onChange={(e) => setChangeForm({ ...changeForm, to_name: e.target.value })}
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
                A scheme change carries cost and purchase dates across schemes. It is never recorded
                as a sale, and nothing suggests taking money out of Tier I.
              </p>
            </form>
          )}

          {formTab === "charge" && (
            <form onSubmit={submitCharge} className="space-y-2">
              {holdings.length === 0 && (
                <p className="text-[12px] text-[var(--cv-warning)]">
                  Record a contribution first; a charge cancels existing units.
                </p>
              )}
              <div className="grid grid-cols-1 sm:grid-cols-4 gap-2 items-end">
                <label className="block sm:col-span-2">
                  <span className={labelCls}>Scheme</span>
                  <select
                    required
                    value={chargeForm.instrument_id}
                    onChange={(e) => {
                      const inst = e.target.value;
                      const h = holdings.find((x) => String(x.instrument_id) === inst);
                      const matching = accountsForHolding(h);
                      setChargeForm({
                        ...chargeForm,
                        instrument_id: inst,
                        account_id: matching[0] ? String(matching[0].id) : chargeForm.account_id,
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
                    value={chargeForm.quantity}
                    onChange={(e) =>
                      setChargeForm({ ...chargeForm, quantity: e.target.value })
                    }
                    className={field}
                  />
                </label>
                <div className="flex gap-2 items-end">
                  <label className="block flex-1">
                    <span className={labelCls}>Date</span>
                    <input
                      required
                      type="date"
                      value={chargeForm.trade_date}
                      onChange={(e) =>
                        setChargeForm({ ...chargeForm, trade_date: e.target.value })
                      }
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
              <p className="text-[11px] text-[var(--cv-ink-muted)]">
                A charge (for example, a scheme charge taken by cancelling units) removes units
                without recording a sale or a taxable gain.
              </p>
            </form>
          )}

          {formTab === "nav" && (
            <form onSubmit={submitNav} className="grid grid-cols-1 sm:grid-cols-4 gap-2 items-end">
              <label className="block sm:col-span-2">
                <span className={labelCls}>Scheme</span>
                <select
                  required
                  value={navForm.instrument_id}
                  onChange={(e) => setNavForm({ ...navForm, instrument_id: e.target.value })}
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
                <span className={labelCls}>NAV date</span>
                <input
                  required
                  type="date"
                  value={navForm.as_of}
                  onChange={(e) => setNavForm({ ...navForm, as_of: e.target.value })}
                  className={field}
                />
              </label>
              <div className="flex gap-2 items-end">
                <label className="block flex-1">
                  <span className={labelCls}>NAV (₹)</span>
                  <input
                    required
                    inputMode="decimal"
                    value={navForm.price}
                    onChange={(e) => setNavForm({ ...navForm, price: e.target.value })}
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
              <p className="text-[11px] text-[var(--cv-ink-muted)] sm:col-span-4">
                Official NPS scheme NAVs are also downloaded by Sync Free Feeds (Protean CRA daily
                bulk file, same file for everyone). Use this form for a NAV you have typed in by
                hand.
              </p>
            </form>
          )}
        </div>
      )}
    </section>
  );
};

export default NpsPanel;
