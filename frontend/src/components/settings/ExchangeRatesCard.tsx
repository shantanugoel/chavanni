import React, { useCallback, useEffect, useRef, useState } from "react";
import type { components } from "../../api/schema";
import { apiJson } from "../../lib/api";
import { todayIst } from "../../lib/istDate";
import { Badge, Button, Callout, Card, Field, Input } from "../ui";

type FxRatesOverviewResponse = components["schemas"]["FxRatesOverviewResponse"];

const MIN_FX_DATE = [1900, "01", "01"].join("-");

export const ExchangeRatesCard: React.FC<{
  onMessage?: (message: string) => void;
  /** The date of a missing rate, when a link asks for it. */
  askedDate?: string | null;
}> = ({ onMessage, askedDate = null }) => {
  const [data, setData] = useState<FxRatesOverviewResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState<string | null>(null);
  const [lookupDate, setLookupDate] = useState(askedDate || todayIst());
  const [manualDate, setManualDate] = useState(askedDate || todayIst());
  const [manualRate, setManualRate] = useState("");
  const [saving, setSaving] = useState(false);
  const [deletingKey, setDeletingKey] = useState<string | null>(null);
  const requestSeqRef = useRef(0);
  const maxDate = todayIst();
  const formRef = useRef<HTMLFormElement | null>(null);

  // The form is far down the page, and the cards above it can still be loading.
  useEffect(() => {
    if (!askedDate || !data) return;
    formRef.current?.scrollIntoView?.({ block: "center" });
    formRef.current
      ?.querySelector<HTMLInputElement>('input[inputmode="decimal"]')
      ?.focus({ preventScroll: true });
    // Only for the link: a later lookup or a saved rate must not move the page.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [askedDate, data === null]);

  const load = useCallback(async (asOf: string) => {
    const reqId = ++requestSeqRef.current;
    setLoading(true);
    setErr(null);
    try {
      const qs = new URLSearchParams({ base: "USD", limit: "10" });
      if (/^\d{4}-\d{2}-\d{2}$/.test(asOf)) qs.set("as_of", asOf);
      const res = await apiJson<FxRatesOverviewResponse>(`/api/fx-rates?${qs.toString()}`);
      if (reqId !== requestSeqRef.current) return;
      setData(res);
    } catch (e) {
      if (reqId !== requestSeqRef.current) return;
      setErr(e instanceof Error ? e.message : "Could not load exchange rates.");
    } finally {
      if (reqId === requestSeqRef.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load(lookupDate);
  }, [load, lookupDate]);

  const handleSaveManual = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setErr(null);
    try {
      await apiJson("/api/fx-rates", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          base: "USD",
          as_of: manualDate.trim(),
          rate: manualRate.trim(),
        }),
      });
      setManualRate("");
      setLookupDate(manualDate.trim());
      await load(manualDate.trim());
      onMessage?.(`Saved manual USD → INR rate for ${manualDate.trim()}.`);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not save exchange rate.");
    } finally {
      setSaving(false);
    }
  };

  const handleDeleteManual = async (base: string, asOf: string) => {
    const key = `${base}:${asOf}`;
    setDeletingKey(key);
    setErr(null);
    try {
      await apiJson(`/api/fx-rates/${encodeURIComponent(base)}/${encodeURIComponent(asOf)}`, {
        method: "DELETE",
      });
      await load(lookupDate);
      onMessage?.(`Removed manual ${base} → INR rate for ${asOf}.`);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not remove manual rate.");
    } finally {
      setDeletingKey(null);
    }
  };

  const lookup = data?.lookup ?? null;

  return (
    <Card className="p-5 space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h2 className="text-lg font-semibold">Exchange Rates (USD → INR)</h2>
          <p className="text-sm text-ink-muted mt-0.5">
            State Bank of India (SBI) daily Telegraphic Transfer (TT) buying rates via{" "}
            <span className="font-mono text-xs">sbi-fx-ratekeeper</span>. Missing days use the last
            published rate up to 7 days back; typed rates override the archive until removed.
          </p>
        </div>
        {data && (
          <div className="text-xs text-ink-muted text-right">
            <div>
              Bundled: {data.bundled_first_date ?? "—"} to {data.bundled_last_date ?? "—"} (
              {data.bundled_days} days)
            </div>
            <div>
              {data.saved_sbi_days > 0
                ? `Synced SBI archive: ${data.saved_sbi_days} days (latest ${data.saved_sbi_last_date})`
                : data.has_foreign_trades
                  ? "Using bundled copy until next SBI sync"
                  : "No foreign-currency trades; automatic download stays idle"}
            </div>
          </div>
        )}
      </div>

      {err && <Callout tone="error">{err}</Callout>}

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <div className="p-3.5 rounded-box border border-rule bg-surface-raised space-y-3">
          <div className="text-sm font-semibold">Check rate for a date</div>
          <div className="flex flex-wrap items-end gap-2">
            <Field label="Date">
              <Input
                type="date"
                size="sm"
                min={MIN_FX_DATE}
                max={maxDate}
                aria-label="Check exchange rate date"
                value={lookupDate}
                onChange={(e) => setLookupDate(e.target.value)}
              />
            </Field>
          </div>
          {loading && !lookup ? (
            <div className="text-sm text-ink-muted">Checking rate…</div>
          ) : lookup ? (
            lookup.found ? (
              <div className="space-y-1 text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono text-base font-semibold">
                    1 USD = ₹{lookup.rate}
                  </span>
                  <Badge tone={lookup.source === "manual" ? "accent" : "neutral"}>
                    {lookup.source_label}
                  </Badge>
                </div>
                <div className="text-xs text-ink-muted">
                  Rate date used: <span className="font-mono">{lookup.as_of}</span>
                  {lookup.carried_back_days != null && lookup.carried_back_days > 0
                    ? ` (carried back ${lookup.carried_back_days} day${lookup.carried_back_days === 1 ? "" : "s"})`
                    : " (exact date)"}
                  {lookup.source_ref && (
                    <>
                      {" · "}
                      <a
                        href={lookup.source_ref}
                        target="_blank"
                        rel="noreferrer"
                        className="underline hover:text-ink"
                      >
                        SBI sheet
                      </a>
                    </>
                  )}
                </div>
              </div>
            ) : (
              <div className="space-y-1.5 text-sm">
                <div className="font-mono text-base font-semibold text-ink-muted">—</div>
                <div className="text-xs text-ink-muted">
                  No SBI rate published within 7 days before {lookup.requested_date}. Enter a rate
                  for this date on the right.
                </div>
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => setManualDate(lookup.requested_date)}
                >
                  Enter rate for {lookup.requested_date}
                </Button>
              </div>
            )
          ) : null}
        </div>

        <form
          ref={formRef}
          onSubmit={(e) => void handleSaveManual(e)}
          className="p-3.5 rounded-box border border-rule bg-surface-raised space-y-3"
        >
          <div className="text-sm font-semibold">Enter a rate by hand</div>
          <div className="flex flex-wrap items-end gap-2">
            <Field label="Date">
              <Input
                type="date"
                size="sm"
                min={MIN_FX_DATE}
                max={maxDate}
                aria-label="Manual exchange rate date"
                required
                value={manualDate}
                onChange={(e) => setManualDate(e.target.value)}
              />
            </Field>
            <Field label="USD → INR (₹)">
              <Input
                type="text"
                inputMode="decimal"
                size="sm"
                mono
                aria-label="Manual USD to INR rate"
                required
                placeholder="e.g. 84.25"
                value={manualRate}
                onChange={(e) => setManualRate(e.target.value)}
              />
            </Field>
            <Button size="sm" variant="primary" type="submit" disabled={saving || !manualRate.trim()}>
              {saving ? "Saving…" : "Save rate"}
            </Button>
          </div>
          <p className="text-xs text-ink-muted">
            Wins over the SBI archive for that date until removed. Future dates are not allowed.
          </p>
        </form>
      </div>

      {(data?.manual_rates?.length ?? 0) > 0 && (
        <div className="space-y-2">
          <h3 className="text-sm font-semibold">Manual rate overrides</h3>
          <div className="border border-rule rounded-box overflow-x-auto" tabIndex={0}>
            <table className="cv-ledger-table text-sm">
              <thead>
                <tr>
                  <th>Date</th>
                  <th>Pair</th>
                  <th className="num">Rate (₹)</th>
                  <th>Source</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {(data?.manual_rates ?? []).map((r) => {
                  const key = `${r.base}:${r.as_of}`;
                  return (
                    <tr key={key}>
                      <td className="font-mono">{r.as_of}</td>
                      <td>
                        {r.base} → {r.quote}
                      </td>
                      <td className="num font-mono">{r.rate}</td>
                      <td>{r.source_label}</td>
                      <td>
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={deletingKey === key}
                          onClick={() => void handleDeleteManual(r.base, r.as_of)}
                        >
                          {deletingKey === key ? "Removing…" : "Remove"}
                        </Button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </Card>
  );
};
