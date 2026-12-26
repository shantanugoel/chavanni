import { ChevronDown, ChevronRight } from "../ui/icons";
import React, { useCallback, useEffect, useState } from "react";
import type { components } from "../../api/schema";
import { apiJson } from "../../lib/api";
import { Money } from "../money/Money";
import { Badge, Button, Callout, Card } from "../ui";
import { ResidencyQuestion } from "./ForeignTax";

type Worksheets = components["schemas"]["ForeignWorksheetsResponse"];
type Assets = components["schemas"]["ForeignAssetsDto"];
type AssetRow = components["schemas"]["ForeignAssetRowDto"];
type Figure = components["schemas"]["AssetFigureDto"];
type Payment = components["schemas"]["AssetPaymentDto"];
type TaxWorksheet = components["schemas"]["ForeignTaxWorksheetDto"];
type MissingPrices = components["schemas"]["MissingPricesResponse"];

const COLUMNS = [
  ["first", "First value"],
  ["highest", "Highest value"],
  ["closing", "Closing value"],
  ["dividends", "Dividends"],
  ["proceeds", "Sale proceeds"],
] as const;
const COLUMN_LABEL: Record<string, string> = Object.fromEntries(COLUMNS);
const KIND_NOTE: Record<AssetRow["kind"], string | null> = {
  company_share: null,
  fund: "ETF or fund",
  unknown: "Company share or fund? Not known",
};
const DATES_SHOWN = 5;

const FigureAmount: React.FC<{ figure: Figure; privacy: boolean }> = ({ figure, privacy }) =>
  figure.state === "not_due" ? (
    <span className="text-ink-muted whitespace-nowrap">Not due yet</span>
  ) : (
    <Money value={figure.amount} privacy={privacy} decimals={2} neutralZero />
  );

/** The dollar value and the rate behind one rupee figure. */
const FigureSource: React.FC<{ figure: Figure; currency: string; privacy: boolean }> = ({
  figure,
  currency,
  privacy,
}) => {
  if (figure.native === null || Number(figure.native) === 0) return null;
  return (
    <span className="text-ink-muted">
      {" "}
      · <Money value={figure.native} privacy={privacy} decimals={2} currency={currency} />
      {figure.on && ` on ${figure.on}`}
      {figure.rate && `, ₹${figure.rate} per ${currency}`}
      {figure.rate_date && figure.rate_date !== figure.on && ` (published ${figure.rate_date})`}
      {figure.price_date && figure.price_date !== figure.on && `, price of ${figure.price_date}`}
    </span>
  );
};

const Payments: React.FC<{
  title: string;
  payments: Payment[];
  currency: string;
  privacy: boolean;
}> = ({ title, payments, currency, privacy }) =>
  payments.length === 0 ? null : (
    <div>
      <p className="font-medium">{title}, at each day&apos;s own rate to compare</p>
      <ul className="space-y-0.5">
        {payments.map((p) => (
          <li key={p.event_id}>
            {p.date}:{" "}
            <Money value={p.native} privacy={privacy} decimals={2} currency={currency} /> ={" "}
            <Money value={p.own_day_amount} privacy={privacy} decimals={2} />
            {p.own_day_rate && (
              <span className="text-ink-muted">
                {" "}
                · ₹{p.own_day_rate} per {currency}
                {p.own_day_rate_date !== p.date && ` (published ${p.own_day_rate_date})`}
              </span>
            )}
          </li>
        ))}
      </ul>
    </div>
  );

const RowDetails: React.FC<{ row: AssetRow; privacy: boolean }> = ({ row, privacy }) => (
  <div className="space-y-3 text-sm">
    <dl className="grid grid-cols-1 sm:grid-cols-[max-content_1fr] gap-x-4 gap-y-1">
      {COLUMNS.map(([key, label]) => (
        <React.Fragment key={key}>
          <dt className="text-ink-muted">{label}</dt>
          <dd>
            <FigureAmount figure={row[key]} privacy={privacy} />
            <FigureSource figure={row[key]} currency={row.currency} privacy={privacy} />
          </dd>
        </React.Fragment>
      ))}
      <dt className="text-ink-muted">Units</dt>
      <dd>
        {row.units_first} at first, {row.units_end ?? "—"} at the end
      </dd>
      <dt className="text-ink-muted">ISIN</dt>
      <dd>
        {row.isin ?? "Not known"}
        {row.isin_country && ` · country code ${row.isin_country}, check it`}
      </dd>
    </dl>
    <Payments
      title="Dividends"
      payments={row.dividend_payments}
      currency={row.currency}
      privacy={privacy}
    />
    <Payments
      title="Sales"
      payments={row.sale_payments}
      currency={row.currency}
      privacy={privacy}
    />
  </div>
);

const ShareName: React.FC<{ row: AssetRow }> = ({ row }) => (
  <div className="min-w-0">
    <div className="font-semibold">{row.instrument_name}</div>
    <div className="text-xs text-ink-muted">
      {row.acquired_as} · {row.acquired ?? "date not known"}
    </div>
    {KIND_NOTE[row.kind] && <div className="text-xs text-warning">{KIND_NOTE[row.kind]}</div>}
    {row.notes.map((note) => (
      <p key={note} className="text-xs text-ink-muted max-w-xs">
        {note}
      </p>
    ))}
  </div>
);

const DetailsToggle: React.FC<{ row: AssetRow; open: boolean; onToggle: () => void }> = ({
  row,
  open,
  onToggle,
}) => (
  <Button
    size="sm"
    variant="ghost"
    aria-expanded={open}
    aria-label={`Details for ${row.instrument_name}, ${row.acquired_as} ${row.acquired ?? ""}`.trim()}
    onClick={onToggle}
  >
    {open ? <ChevronDown aria-hidden /> : <ChevronRight aria-hidden />}
    Details
  </Button>
);

const MissingList: React.FC<{
  assets: Assets;
  busy: boolean;
  result: string | null;
  onGetPrices: () => void;
  onOpenHolding: (instrumentId: number) => void;
}> = ({ assets, busy, result, onGetPrices, onOpenHolding }) => (
  <Card as="section" className="p-4 space-y-3" aria-label="Missing for Schedule FA">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="text-md font-semibold">Missing for Schedule FA</h2>
      {assets.can_fetch_prices && (
        <Button size="sm" variant="secondary" loading={busy} onClick={onGetPrices}>
          Get missing prices
        </Button>
      )}
    </div>
    {assets.can_fetch_prices && (
      <p className="text-sm text-ink-muted">
        This asks Yahoo Finance for the price history of these shares, including any you&apos;ve
        sold.
      </p>
    )}
    <div role="status">{result && <Callout tone="info">{result}</Callout>}</div>
    <ul className="divide-y divide-rule text-sm">
      {assets.missing.map((item) => (
        <li
          key={`${item.kind}-${item.instrument_id}-${item.what_to_do}`}
          className="py-2 flex flex-wrap items-start justify-between gap-x-4 gap-y-1"
        >
          <div className="min-w-0 flex-1 basis-72 space-y-0.5">
            <p>
              <span className="font-semibold">{item.instrument_name}</span>
              {item.columns.length > 0 && (
                <span className="text-ink-muted">
                  {" "}
                  · {item.columns.map((c) => COLUMN_LABEL[c] ?? c).join(", ")}
                </span>
              )}
            </p>
            <p>{item.what_to_do}</p>
            {item.dates.length > 0 && (
              <p className="text-ink-muted">
                {item.dates.slice(0, DATES_SHOWN).join(", ")}
                {item.dates.length > DATES_SHOWN &&
                  ` and ${item.dates.length - DATES_SHOWN} more days`}
              </p>
            )}
          </div>
          {item.kind !== "rate" && (
            <Button
              size="sm"
              variant="link"
              aria-label={`Open holding: ${item.instrument_name}`}
              onClick={() => onOpenHolding(item.instrument_id)}
            >
              Open holding
            </Button>
          )}
        </li>
      ))}
    </ul>
  </Card>
);

const AssetsTable: React.FC<{ assets: Assets; privacy: boolean }> = ({ assets, privacy }) => {
  const [openRow, setOpenRow] = useState<string | null>(null);
  const toggle = (id: string) => setOpenRow((prev) => (prev === id ? null : id));
  const totals: Record<string, Figure | null> = {
    closing: assets.closing_total,
    dividends: assets.dividends_total,
    proceeds: assets.proceeds_total,
  };
  return (
    <>
      <Card className="hidden md:block overflow-x-auto" tabIndex={0} aria-label="Table A3 rows">
        <table className="cv-ledger-table">
          <thead>
            <tr>
              <th>Share</th>
              {COLUMNS.map(([key, label]) => (
                <th key={key} className="num">
                  {label}
                </th>
              ))}
              <th>
                <span className="sr-only">Rates and payments</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {assets.rows.map((row) => (
              <React.Fragment key={row.row_id}>
                <tr>
                  <td>
                    <ShareName row={row} />
                  </td>
                  {COLUMNS.map(([key]) => (
                    <td key={key} className="num">
                      <FigureAmount figure={row[key]} privacy={privacy} />
                    </td>
                  ))}
                  <td>
                    <DetailsToggle
                      row={row}
                      open={openRow === row.row_id}
                      onToggle={() => toggle(row.row_id)}
                    />
                  </td>
                </tr>
                {openRow === row.row_id && (
                  <tr className="cv-expanded-row">
                    <td colSpan={COLUMNS.length + 2}>
                      <div className="cv-expanded-cell">
                        <RowDetails row={row} privacy={privacy} />
                      </div>
                    </td>
                  </tr>
                )}
              </React.Fragment>
            ))}
            {assets.untied.map((u) => (
              <tr key={`${u.instrument_id}-${u.column}-${u.reason}`}>
                <td>
                  <div className="font-semibold">{u.instrument_name}</div>
                  <div className="text-xs text-ink-muted">Not tied to a purchase. {u.reason}</div>
                </td>
                {COLUMNS.map(([key]) => (
                  <td key={key} className="num">
                    {key === u.column && <FigureAmount figure={u.figure} privacy={privacy} />}
                  </td>
                ))}
                <td />
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr>
              <td>Total</td>
              {COLUMNS.map(([key]) => {
                const total = totals[key];
                return (
                  <td key={key} className="num">
                    {total && <FigureAmount figure={total} privacy={privacy} />}
                  </td>
                );
              })}
              <td />
            </tr>
          </tfoot>
        </table>
      </Card>

      <div className="md:hidden space-y-3">
        {assets.rows.map((row) => (
          <Card key={row.row_id} className="p-4 space-y-2">
            <div className="flex items-start justify-between gap-2">
              <ShareName row={row} />
              <DetailsToggle
                row={row}
                open={openRow === row.row_id}
                onToggle={() => toggle(row.row_id)}
              />
            </div>
            {openRow === row.row_id ? (
              <RowDetails row={row} privacy={privacy} />
            ) : (
              <dl className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-1 text-sm">
                {COLUMNS.map(([key, label]) => (
                  <React.Fragment key={key}>
                    <dt className="text-ink-muted">{label}</dt>
                    <dd className="text-right">
                      <FigureAmount figure={row[key]} privacy={privacy} />
                    </dd>
                  </React.Fragment>
                ))}
              </dl>
            )}
          </Card>
        ))}
        {assets.untied.map((u) => (
          <Card key={`${u.instrument_id}-${u.column}-${u.reason}`} className="p-4 text-sm space-y-1">
            <p className="font-semibold">{u.instrument_name}</p>
            <p className="text-ink-muted">Not tied to a purchase. {u.reason}</p>
            <p>
              {COLUMN_LABEL[u.column]}: <FigureAmount figure={u.figure} privacy={privacy} />
            </p>
          </Card>
        ))}
        <Card className="p-4">
          <h3 className="font-semibold text-md">Total</h3>
          <dl className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-1 text-sm">
            {COLUMNS.map(([key, label]) => {
              const total = totals[key];
              return total ? (
                <React.Fragment key={key}>
                  <dt className="text-ink-muted">{label}</dt>
                  <dd className="text-right font-semibold">
                    <FigureAmount figure={total} privacy={privacy} />
                  </dd>
                </React.Fragment>
              ) : null;
            })}
          </dl>
        </Card>
      </div>
    </>
  );
};

const ForeignTaxSection: React.FC<{ tax: TaxWorksheet; fy: string; privacy: boolean }> = ({
  tax,
  fy,
  privacy,
}) => (
  <section className="space-y-3" aria-labelledby="foreign-tax-heading">
    <div>
      <h2 id="foreign-tax-heading" className="text-lg font-semibold">
        Foreign tax for {tax.form}
      </h2>
      <p className="text-sm text-ink-muted">Dividends paid in FY {fy}, April to March.</p>
    </div>
    {tax.accountant_note && (
      <Callout tone={tax.accountant === "not_reached" ? "info" : "warning"}>
        {tax.accountant_note}
      </Callout>
    )}
    {tax.rows.length === 0 ? (
      // With one left out, its reason below says what happened.
      tax.left_out.length === 0 && <p className="text-sm">No foreign dividends in this year.</p>
    ) : (
      <Card className="divide-y divide-rule">
        {tax.rows.map((row) => (
          <div
            key={`${row.country}-${row.currency}-${row.tax_status}`}
            className="p-4 grid grid-cols-1 sm:grid-cols-3 gap-x-4 gap-y-2 text-sm"
          >
            <div>
              <div className="font-semibold">{row.country ?? "Country not recorded"}</div>
              <div className="text-xs text-ink-muted">
                {row.dividends} {row.dividends === 1 ? "dividend" : "dividends"}
              </div>
            </div>
            <div>
              <div className="text-ink-muted">Income</div>
              <Money value={row.income} privacy={privacy} decimals={2} />
              <span className="text-ink-muted">
                {" "}
                ·{" "}
                <Money
                  value={row.native_income}
                  privacy={privacy}
                  decimals={2}
                  currency={row.currency}
                />
              </span>
            </div>
            <div>
              <div className="text-ink-muted">Foreign tax</div>
              {row.tax_status === "not_recorded" ? (
                <span className="text-warning">Not recorded. Edit the dividend to add it.</span>
              ) : (
                <>
                  <Money value={row.tax} privacy={privacy} decimals={2} />
                  <span className="text-ink-muted">
                    {" "}
                    ·{" "}
                    <Money
                      value={row.native_tax}
                      privacy={privacy}
                      decimals={2}
                      currency={row.currency}
                    />
                  </span>
                </>
              )}
            </div>
          </div>
        ))}
        <div className="p-4 text-sm font-semibold">
          Foreign tax in all: <Money value={tax.tax_total} privacy={privacy} decimals={2} />
        </div>
      </Card>
    )}
    <Notes notes={[...tax.left_out, ...tax.notes]} />
  </section>
);

const Notes: React.FC<{ notes: string[] }> = ({ notes }) => (
  <ul className="list-disc pl-5 space-y-1 text-sm text-ink-muted max-w-3xl">
    {notes.map((note) => (
      <li key={note}>{note}</li>
    ))}
  </ul>
);

/** Schedule FA by calendar year and foreign tax by financial year, for one person. */
export const ForeignAssetsTab: React.FC<{
  panId: string;
  name: string;
  /** Loaded again after every change, so the worksheets follow it. */
  gains: components["schemas"]["GainsResponse"];
  privacy: boolean;
  onAnswer: (answer: boolean | null) => Promise<void>;
  onOpenHolding: (instrumentId: number) => void;
  /** Loads the page's figures again after new prices are saved. */
  onPricesSaved: () => Promise<void>;
}> = ({ panId, name, gains, privacy, onAnswer, onOpenHolding, onPricesSaved }) => {
  const { fy } = gains;
  const [data, setData] = useState<Worksheets | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [priceResult, setPriceResult] = useState<string | null>(null);

  const load = useCallback(
    async (signal?: AbortSignal) => {
      const query = new URLSearchParams({ fy, pan_id: panId });
      try {
        const loaded = await apiJson<Worksheets>(`/api/tax/foreign-worksheets?${query}`, { signal });
        setData(loaded);
        setErr(null);
      } catch (e) {
        if (signal?.aborted) return;
        setErr(e instanceof Error ? e.message : "Could not load the worksheets.");
      }
    },
    [fy, panId]
  );
  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load, gains]);

  const getPrices = async () => {
    setBusy(true);
    setPriceResult(null);
    try {
      const got = await apiJson<MissingPrices>("/api/tax/foreign-worksheets/prices", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ fy, pan_id: panId }),
      });
      setPriceResult(
        got.message ?? "Asked Yahoo Finance. Days still listed below need a price by hand."
      );
      await Promise.all([load(), onPricesSaved()]);
    } catch (e) {
      setPriceResult(e instanceof Error ? e.message : "Could not get the prices.");
    } finally {
      setBusy(false);
    }
  };

  if (!data) {
    return err ? (
      <Callout tone="error" action={<Button size="sm" onClick={() => void load()}>Try again</Button>}>
        {err}
      </Callout>
    ) : (
      <Card className="p-4 text-sm text-ink-muted" aria-busy="true">
        Loading the worksheets…
      </Card>
    );
  }
  const { assets, tax } = data;
  const residency = assets?.residency ?? gains.foreign_tax?.residency ?? "unknown";
  const year = fy.slice(0, 4);
  return (
    <div className="space-y-5">
      {err && <Callout tone="error">{err}</Callout>}
      <Card as="section" className="p-4 space-y-3" aria-label="Foreign assets">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-md font-semibold">Foreign assets</h2>
          <Badge tone="warning">Not verified</Badge>
        </div>
        <p className="text-sm leading-relaxed max-w-3xl">
          {assets?.disclaimer ?? tax?.disclaimer ?? gains.foreign_tax?.disclaimer}
        </p>
        <ResidencyQuestion
          residency={residency}
          effect={{
            yes: "Schedule FA applies to this year's return.",
            no: "Schedule FA doesn't apply to this year's return, so there is nothing to fill in.",
            unknown:
              "Schedule FA is only for someone who was. Answer to see the figures. Each tax year has its own answer.",
          }}
          fy={fy}
          name={name}
          onAnswer={onAnswer}
        />
      </Card>

      {residency === "yes" && (
        <section className="space-y-3" aria-labelledby="schedule-fa-heading">
          <div>
            <h2 id="schedule-fa-heading" className="text-lg font-semibold">
              Schedule FA, table A3
            </h2>
            <p className="text-sm text-ink-muted">
              1 January to 31 December {year}, for the FY {fy} return.
              {assets && !assets.year_confirmed && " Check the return form for these dates."}
            </p>
          </div>
          {assets === null ||
          assets.rows.length + assets.untied.length + assets.missing.length === 0 ? (
            <p className="text-sm">No foreign shares held in {year}.</p>
          ) : (
            <>
              {!assets.year_over && (
                <Callout tone="info">
                  {year} isn&apos;t over. Figures that need the 31 December price or rate come after
                  that.
                </Callout>
              )}
              {assets.missing.length > 0 && (
                <MissingList
                  assets={assets}
                  busy={busy}
                  result={priceResult}
                  onGetPrices={() => void getPrices()}
                  onOpenHolding={onOpenHolding}
                />
              )}
              {assets.missing.length === 0 && priceResult && (
                <div role="status">
                  <Callout tone="success">All prices are in.</Callout>
                </div>
              )}
              <AssetsTable assets={assets} privacy={privacy} />
              <Notes notes={assets.notes} />
            </>
          )}
        </section>
      )}

      {tax && <ForeignTaxSection tax={tax} fy={fy} privacy={privacy} />}
    </div>
  );
};
