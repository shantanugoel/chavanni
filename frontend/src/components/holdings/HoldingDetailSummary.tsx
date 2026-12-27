import { Plus } from "../ui/icons";
import React, { useEffect, useState } from "react";
import type { components } from "../../api/schema";
import { apiJson } from "../../lib/api";
import { todayIst } from "../../lib/istDate";
import { currencySymbol } from "../../lib/manualEntry";
import { QualityBadge } from "../common/QualityBadge";
import { Money, ReturnBadge } from "../money/Money";
import { unmatchedSectionTitle } from "../../lib/unmatched";
import { accountNameWithOwner } from "../../lib/pan";
import { Fmv2018Panel } from "./Fmv2018Panel";
import { SgbDetailsPanel } from "./SgbDetailsPanel";
import { TaxClassPanel } from "./TaxClassPanel";
import { Button, Callout, Field, Input } from "../ui";
import { eventTypeLabel, PRICE_SOURCE_LABELS } from "../../lib/labels";
import { maskInrText } from "../../lib/privacy";
const IndianListingControl: React.FC<{
  instrumentId: number;
  isin: string | null;
  listingStatus: string;
  indianListed: boolean | null;
  onChanged: () => Promise<void>;
}> = ({ instrumentId, isin, listingStatus, indianListed, onChanged }) => {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  if (listingStatus === "not_applicable") return null;

  const isForeignIsin = Boolean(isin && !isin.toUpperCase().startsWith("IN"));

  const save = async (next: boolean | null) => {
    setBusy(true);
    setErr(null);
    try {
      await apiJson(`/api/instruments/${instrumentId}/listing`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ indian_listed: next }),
      });
      await onChanged();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not update Indian listing status.");
    } finally {
      setBusy(false);
    }
  };

  const label =
    listingStatus === "listed_in_india"
      ? "Listed in India"
      : listingStatus === "not_listed_in_india"
        ? "Not listed in India"
        : "Listing not known";

  return (
    <div
      className="p-3 rounded-box border border-rule bg-surface-sunken/50 space-y-2"
      data-testid="indian-listing-control"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-sm">
          <span className="font-medium text-ink">Indian exchange listing:</span>{" "}
          <span className="text-ink-muted">{label}</span>
        </div>
        {!isForeignIsin && (
          <div className="flex flex-wrap items-center gap-1.5">
            <Button
              size="sm"
              variant={listingStatus === "listed_in_india" ? "primary" : "secondary"}
              disabled={busy || listingStatus === "listed_in_india"}
              onClick={() => void save(true)}
            >
              Listed in India
            </Button>
            <Button
              size="sm"
              variant={listingStatus === "not_listed_in_india" ? "primary" : "secondary"}
              disabled={busy || listingStatus === "not_listed_in_india"}
              onClick={() => void save(false)}
            >
              Not listed
            </Button>
            {indianListed !== null && (
              <Button size="sm" disabled={busy} onClick={() => void save(null)}>
                Reset
              </Button>
            )}
          </div>
        )}
      </div>
      {err && <Callout tone="error">{err}</Callout>}
    </div>
  );
};

const CompanyShareControl: React.FC<{
  instrumentId: number;
  status: string;
  onChanged: () => Promise<void>;
}> = ({ instrumentId, status, onChanged }) => {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const save = async (companyShare: boolean) => {
    setBusy(true);
    setErr(null);
    try {
      await apiJson("/api/instruments/company-share/batch", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          answers: [{ instrument_id: instrumentId, company_share: companyShare }],
        }),
      });
      await onChanged();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not save the answer.");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="p-3 rounded-box border border-rule bg-surface-sunken/50 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-sm font-medium text-ink">Company share, or ETF or fund?</span>
        <div className="flex flex-wrap items-center gap-1.5">
          {([["company_share", true, "Company share"], ["fund", false, "ETF or fund"]] as const).map(
            ([value, answer, label]) => (
              <Button
                key={value}
                size="sm"
                variant={status === value ? "primary" : "secondary"}
                aria-pressed={status === value}
                disabled={busy || status === value}
                onClick={() => void save(answer)}
              >
                {label}
              </Button>
            )
          )}
        </div>
      </div>
      {err && <Callout tone="error">{err}</Callout>}
    </div>
  );
};

const MIN_PRICE_DATE = [1900, "01", "01"].join("-");

const ManualPricePanel: React.FC<{
  holding: components["schemas"]["HoldingDto"];
  privacy: boolean;
  openSignal: number;
  containerRef?: React.RefObject<HTMLDivElement | null>;
  onChanged: () => Promise<void>;
}> = ({ holding, privacy, openSignal, containerRef, onChanged }) => {
  const currency = (holding.currency || "INR").toUpperCase();
  const isForeign = currency !== "INR";
  const isManualPrice = holding.price_source === "manual";
  const canManualPrice = holding.takes_manual_price;
  // The price is saved; only the rate to turn it into rupees is missing.
  const rateMissing = Boolean(holding.fx_missing_date);
  const priceMissing =
    canManualPrice && !rateMissing && holding.market_value === null && Number(holding.units) > 0;
  const defaultDate = isManualPrice && holding.price_date ? holding.price_date : todayIst();
  const defaultPrice = isManualPrice
    ? (isForeign ? holding.native_latest_price : holding.latest_price) || ""
    : "";
  const [editing, setEditing] = useState(false);
  const [asOf, setAsOf] = useState(() => defaultDate);
  const [price, setPrice] = useState(() => defaultPrice);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    setEditing(false);
    setErr(null);
    setAsOf(defaultDate);
    setPrice(defaultPrice);
  }, [holding.instrument_id, defaultDate, defaultPrice]);

  useEffect(() => {
    if (openSignal > 0 && canManualPrice) {
      setAsOf(defaultDate);
      setPrice(defaultPrice);
      setEditing(true);
      setErr(null);
    }
  }, [openSignal, canManualPrice, defaultDate, defaultPrice]);

  if (!isForeign && !editing && !isManualPrice && !priceMissing) return null;

  const sym = currencySymbol(currency);
  const sourceLabel = holding.price_source
    ? (PRICE_SOURCE_LABELS[holding.price_source] ?? holding.price_source)
    : null;

  const savePrice = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      await apiJson(`/api/instruments/${holding.instrument_id}/price`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ as_of: asOf, price: price.trim() }),
      });
      setEditing(false);
      await onChanged();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Could not save price.");
    } finally {
      setBusy(false);
    }
  };

  const deleteManual = async () => {
    if (!holding.price_date) return;
    setBusy(true);
    setErr(null);
    try {
      await apiJson(
        `/api/instruments/${holding.instrument_id}/price?as_of=${encodeURIComponent(holding.price_date)}`,
        { method: "DELETE" }
      );
      setEditing(false);
      await onChanged();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Could not remove typed price.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      ref={containerRef}
      className="p-3 rounded-box border border-rule bg-surface space-y-2.5"
      data-testid={isForeign ? "foreign-price-summary" : "manual-price-panel"}
    >
      {isForeign && (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div className="space-y-0.5 min-w-0">
            <div className="text-xs label-case tracking-wider font-semibold text-ink-muted">
              Latest price ({currency})
            </div>
            <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
              <span className="text-base font-semibold">
                <Money
                  value={holding.native_latest_price ?? null}
                  currency={currency}
                  privacy={privacy}
                  decimals={2}
                />
              </span>
              {holding.latest_price != null && (
                <span className="text-xs text-ink-muted">
                  (<Money value={holding.latest_price} privacy={privacy} decimals={2} />)
                </span>
              )}
            </div>
            <div className="text-xs text-ink-muted space-y-0.5">
              {holding.price_date ? (
                <div>
                  Price date: <span className="font-mono-code">{holding.price_date}</span>
                  {sourceLabel ? ` · ${sourceLabel}` : ""}
                </div>
              ) : rateMissing ? null : (
                <div>No price stored</div>
              )}
              {rateMissing && (
                <div>
                  No {currency} exchange rate for{" "}
                  <span className="font-mono-code">{holding.fx_missing_date}</span>, so there is no
                  rupee value.
                </div>
              )}
              {holding.fx_rate_date && (
                <div>
                  FX rate:{" "}
                  <span className="font-mono-code">
                    {holding.fx_rate ? `1 ${currency} = ₹${Number(holding.fx_rate).toFixed(2)}` : "—"}
                  </span>{" "}
                  (<span className="font-mono-code">{holding.fx_rate_date}</span>)
                </div>
              )}
            </div>
          </div>

          <div className="space-y-0.5 min-w-0">
            <div
              className="text-xs label-case tracking-wider font-semibold text-ink-muted"
              title="Each session's close is converted at that session's SBI rate, so this can differ from the rupee value change when today's rate moves."
            >
              Day&apos;s change
            </div>
            <div className="text-base font-semibold">
              {holding.day_change !== null ? (
                <Money
                  value={holding.day_change}
                  privacy={privacy}
                  decimals={2}
                  signed
                  showArrow
                  pct={holding.day_change_pct}
                  wrapPct
                />
              ) : (
                <span className="text-ink-muted">—</span>
              )}
            </div>
            {holding.native_day_change != null && (
              <div className="text-xs text-ink-muted">
                <Money
                  value={holding.native_day_change}
                  currency={currency}
                  privacy={privacy}
                  decimals={2}
                  signed
                  showArrow
                  pct={holding.native_day_change_pct}
                  wrapPct
                />
              </div>
            )}
          </div>
        </div>
      )}

      {!isForeign && isManualPrice && !editing && (
        <div className="text-xs text-ink-muted">
          Typed price:{" "}
          <span className="font-semibold text-ink">
            <Money value={holding.latest_price} privacy={privacy} decimals={2} />
          </span>
          {holding.price_date ? (
            <>
              {" "}
              on <span className="font-mono-code">{holding.price_date}</span>
            </>
          ) : null}
        </div>
      )}

      {!isForeign && priceMissing && !editing && (
        <div className="text-xs text-ink-muted">No price stored</div>
      )}

      {canManualPrice && !editing && (
        <div className="flex flex-wrap items-center gap-2 pt-0.5">
          <Button
            size="sm"
            variant="secondary"
            onClick={() => {
              setErr(null);
              setEditing(true);
            }}
          >
            {holding.price_date || rateMissing ? "Enter price by hand" : "Set price"}
          </Button>
          {holding.price_source === "manual" && holding.price_date && (
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => void deleteManual()}>
              Remove typed price
            </Button>
          )}
        </div>
      )}

      {canManualPrice && editing && (
        <form onSubmit={savePrice} className="space-y-2 pt-1 border-t border-rule">
          <div className="text-xs font-semibold text-ink">
            Enter closing price ({currency})
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            <Field label="Price date">
              <Input
                type="date"
                required
                min={MIN_PRICE_DATE}
                max={todayIst()}
                value={asOf}
                onChange={(e) => setAsOf(e.target.value)}
              />
            </Field>
            <Field label={`Closing price (${sym})`}>
              <Input
                type="text"
                inputMode="decimal"
                required
                placeholder="0.00"
                value={price}
                onChange={(e) => setPrice(e.target.value)}
              />
            </Field>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button type="submit" size="sm" variant="primary" disabled={busy}>
              {busy ? "Saving…" : "Save price"}
            </Button>
            <Button
              type="button"
              size="sm"
              variant="secondary"
              disabled={busy}
              onClick={() => {
                setEditing(false);
                setErr(null);
              }}
            >
              Cancel
            </Button>
            {holding.price_source === "manual" && holding.price_date && (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                disabled={busy}
                onClick={() => void deleteManual()}
              >
                Remove typed price
              </Button>
            )}
          </div>
        </form>
      )}
      {err && <Callout tone="error">{err}</Callout>}
    </div>
  );
};

export const HoldingDetailSummary: React.FC<{
  detail: components["schemas"]["HoldingDetailResponse"];
  privacy: boolean;
  isSoldOut: boolean;
  unmatchedSales: NonNullable<components["schemas"]["HoldingDetailResponse"]["holding"]["unmatched_sales"]>;
  fmvMissingDetail: boolean;
  selectedPan?: string;
  pans?: components["schemas"]["PanDto"][];
  taxClassRef: React.RefObject<HTMLDivElement | null>;
  fmvRef: React.RefObject<HTMLDivElement | null>;
  fmvEditSignal: number;
  priceRef?: React.RefObject<HTMLDivElement | null>;
  priceEditSignal?: number;
  onSgbDetailsChanged: (instrumentId: number, payload: Record<string, string>) => Promise<void>;
  onTaxClassChanged: () => Promise<void>;
  onFmvChanged: () => Promise<void>;
  onQuickAddTransaction: (holding: components["schemas"]["HoldingDto"]) => void;
  ownerByAccount?: Map<number, string | null>;
}> = ({
  detail,
  privacy,
  isSoldOut,
  unmatchedSales,
  fmvMissingDetail,
  selectedPan,
  pans,
  taxClassRef,
  fmvRef,
  fmvEditSignal,
  priceRef,
  priceEditSignal = 0,
  onSgbDetailsChanged,
  onTaxClassChanged,
  onFmvChanged,
  onQuickAddTransaction,
  ownerByAccount = new Map(),
}) => {
  const holdingCcy = (detail.holding.currency || "INR").toUpperCase();
  const isForeign = holdingCcy !== "INR";
  return (
  <>
          <div className="grid grid-cols-2 gap-3 p-3.5 rounded-box border border-rule bg-surface">
            <div className="space-y-0.5 min-w-0">
              <div className="text-xs label-case tracking-wider font-semibold text-ink-muted">
                Market value
              </div>
              <div className="text-lg font-semibold">
                {isSoldOut ? (
                  <span className="text-ink-muted" title="No units held">
                    —
                  </span>
                ) : detail.holding.market_value === null ? (
                  <span className="inline-flex items-center gap-1">
                    <Money value={null} privacy={privacy} decimals={2} />
                    <QualityBadge quality={detail.holding.quality} subject="Market value" compact />
                  </span>
                ) : (
                  <Money value={detail.holding.market_value} privacy={privacy} decimals={2} />
                )}
              </div>
              {isForeign && !isSoldOut && detail.holding.native_market_value != null && (
                <div className="text-xs text-ink-muted">
                  <Money
                    value={detail.holding.native_market_value}
                    currency={holdingCcy}
                    privacy={privacy}
                    decimals={2}
                  />
                </div>
              )}
            </div>
            <div className="space-y-0.5 min-w-0">
              <div className="text-xs label-case tracking-wider font-semibold text-ink-muted">
                Unrealized P&amp;L
              </div>
              <div className="text-md font-semibold">
                {isSoldOut ? (
                  <span className="text-ink-muted" title="No units held">
                    —
                  </span>
                ) : detail.holding.unrealized_gain === null ? (
                  <span className="inline-flex items-center gap-1">
                    <Money value={null} privacy={privacy} decimals={2} />
                    <QualityBadge quality={detail.holding.quality} subject="Unrealized P&L" compact />
                  </span>
                ) : (
                  <Money
                    value={detail.holding.unrealized_gain}
                    privacy={privacy}
                    decimals={2}
                    signed
                    showArrow
                    pct={detail.holding.unrealized_gain_pct}
                    wrapPct
                  />
                )}
              </div>
              {isForeign && !isSoldOut && detail.holding.native_unrealized_gain != null && (
                <div className="text-xs text-ink-muted">
                  <Money
                    value={detail.holding.native_unrealized_gain}
                    currency={holdingCcy}
                    privacy={privacy}
                    decimals={2}
                    signed
                    showArrow
                    pct={detail.holding.native_unrealized_gain_pct}
                    wrapPct
                  />
                </div>
              )}
              {isForeign &&
                !isSoldOut &&
                detail.holding.share_gain_inr != null &&
                detail.holding.fx_gain_inr != null && (
                  <div
                    className="text-2xs text-ink-muted space-y-0.5 pt-0.5"
                    data-testid="foreign-gain-split"
                  >
                    <div>
                      Share price:{" "}
                      <Money
                        value={detail.holding.share_gain_inr}
                        privacy={privacy}
                        decimals={2}
                        signed
                      />
                    </div>
                    <div>
                      Rupee (FX):{" "}
                      <Money
                        value={detail.holding.fx_gain_inr}
                        privacy={privacy}
                        decimals={2}
                        signed
                      />
                    </div>
                  </div>
                )}
            </div>
            <div className="space-y-0.5 min-w-0">
              <div className="text-xs label-case tracking-wider font-semibold text-ink-muted">
                Cost basis
              </div>
              <div className="text-base font-normal">
                {isSoldOut ? (
                  <span className="text-ink-muted" title="No units held">
                    —
                  </span>
                ) : detail.holding.cost_basis === null ? (
                  <span className="inline-flex items-center gap-1">
                    <Money value={null} privacy={privacy} decimals={2} />
                    <QualityBadge quality={detail.holding.quality} subject="Cost basis" compact />
                  </span>
                ) : (
                  <Money value={detail.holding.cost_basis} privacy={privacy} decimals={2} />
                )}
              </div>
              {isForeign && !isSoldOut && detail.holding.native_cost_basis != null && (
                <div className="text-xs text-ink-muted">
                  <Money
                    value={detail.holding.native_cost_basis}
                    currency={holdingCcy}
                    privacy={privacy}
                    decimals={2}
                  />
                  {detail.holding.native_avg_cost != null && (
                    <span>
                      {" "}
                      (avg{" "}
                      <Money
                        value={detail.holding.native_avg_cost}
                        currency={holdingCcy}
                        privacy={privacy}
                        decimals={2}
                      />
                      )
                    </span>
                  )}
                </div>
              )}
            </div>
            <div className="space-y-0.5 min-w-0">
              <div className="text-xs label-case tracking-wider font-semibold text-ink-muted">
                XIRR Return
              </div>
              <div className="whitespace-nowrap">
                <ReturnBadge
                  kind="XIRR"
                  ratePct={detail.holding.xirr_pct}
                  annualised={detail.holding.xirr_annualised}
                  leftOutNote={detail.holding.xirr_note}
                  compact
                />
              </div>
            </div>
          </div>

          <ManualPricePanel
            holding={detail.holding}
            privacy={privacy}
            openSignal={priceEditSignal}
            containerRef={priceRef}
            onChanged={onFmvChanged}
          />



          {detail.holding.quality_note && (
            <div role="note">
              <Callout tone="info">
                {privacy ? maskInrText(detail.holding.quality_note) : detail.holding.quality_note}
              </Callout>
            </div>
          )}

          {detail.reconcile_corporate_action_hint && (
            <div
              role="note"
              className="p-2.5 rounded-box border border-accent/40 bg-accent/5 text-sm text-ink leading-snug"
            >
              {detail.reconcile_corporate_action_hint}
            </div>
          )}

          {detail.holding.kind === "sgb" && (
            <SgbDetailsPanel
              details={detail.holding.sgb_details}
              privacy={privacy}
              onSubmit={(payload) =>
                onSgbDetailsChanged(detail.holding.instrument_id, payload)
              }
            />
          )}

          {Number(detail.holding.bonus_stripping_adjustment ?? "0") > 0 && (
            <div role="note">
              <Callout
                tone="warning"
                title={
                  <>
                    Bonus-stripping adjustment{" "}
                    <Money
                      value={detail.holding.bonus_stripping_adjustment}
                      privacy={privacy}
                      decimals={2}
                    />
                  </>
                }
              >
                <p className="leading-snug">
                  Paid cost stays <Money value={detail.holding.cost_basis} privacy={privacy} decimals={2} />.
                  Tax cost is <Money value={detail.holding.tax_cost_basis} privacy={privacy} decimals={2} />,
                  which includes the ignored loss added to the bonus units.
                </p>
                {detail.holding.bonus_stripping_note && (
                  <p className="mt-1 text-sm leading-snug">
                    {privacy
                      ? maskInrText(detail.holding.bonus_stripping_note)
                      : detail.holding.bonus_stripping_note}
                  </p>
                )}
              </Callout>
            </div>
          )}

          {detail.pending_bonus.length > 0 && (
            <div role="note">
              <Callout
                tone="warning"
                title={detail.holding.pending_bonus_note || "Bonus shares not credited yet"}
              >
                <ul className="space-y-0.5 text-ink">
                  {detail.pending_bonus.map((due) => (
                    <li key={`${due.action_id}-${due.account_label}`}>
                      {due.note}
                      <span className="block text-sm text-ink-muted">{due.account_label}</span>
                    </li>
                  ))}
                </ul>
                <p className="mt-1 text-sm leading-snug">
                  Their value is counted from the ex-date at today's price, because the price already
                  reflects the bonus. The units are added on the allotment date.
                </p>
              </Callout>
            </div>
          )}

          {(detail.holding.kind === "mutual_fund" || detail.holding.kind === "etf") && (
            <div ref={taxClassRef} tabIndex={-1} className="outline-none">
              <TaxClassPanel
                instrumentId={detail.holding.instrument_id}
                privacy={privacy}
                pans={pans}
                selectedPan={selectedPan}
                onChanged={onTaxClassChanged}
              />
            </div>
          )}

          {unmatchedSales.length > 0 && (
            <div role="note">
              <Callout
                tone="warning"
                title={
                  <span className="flex flex-wrap items-center gap-2">
                    <span>
                      {unmatchedSectionTitle(unmatchedSales)} ({unmatchedSales.length})
                    </span>
                    <QualityBadge quality={detail.holding.quality} subject={detail.holding.name} compact />
                  </span>
                }
              >
              <ul className="space-y-1 text-ink">
                {unmatchedSales.map((sale) => (
                  <li key={sale.event_id}>
                    <span className="font-mono-figure">{sale.sell_date}</span> ·{" "}
                    {Number(sale.units).toLocaleString("en-IN", {
                      maximumFractionDigits: 4,
                    })}{" "}
                    units ({eventTypeLabel(sale.event_type)}) · {accountNameWithOwner(sale.account_label, ownerByAccount.get(sale.account_id))}
                    <span className="block text-sm text-ink-muted">
                      {sale.cause}
                    </span>
                  </li>
                ))}
              </ul>
              </Callout>
            </div>
          )}

          {detail.holding.kind !== "fixed_deposit" && (
            <Button
              onClick={() => onQuickAddTransaction(detail.holding)}
              icon={<Plus />}
              className="w-full"
            >
              <span>Record transaction for this holding</span>
            </Button>
          )}

          {detail.listing_status && detail.listing_status !== "not_applicable" && (
            <IndianListingControl
              instrumentId={detail.holding.instrument_id}
              isin={detail.holding.isin ?? null}
              listingStatus={detail.listing_status}
              indianListed={detail.indian_listed ?? null}
              onChanged={onTaxClassChanged}
            />
          )}

          {detail.foreign_company_share && (
            <CompanyShareControl
              instrumentId={detail.holding.instrument_id}
              status={detail.foreign_company_share}
              onChanged={onTaxClassChanged}
            />
          )}

          {(detail.fmv_2018_applicable ||
            detail.fmv_2018_01_31 !== null ||
            fmvMissingDetail) && (
            <div ref={fmvRef} tabIndex={-1} className="outline-none">
              <Fmv2018Panel
                instrumentId={detail.holding.instrument_id}
                fmv={detail.fmv_2018_01_31}
                sourceLabel={detail.fmv_2018_source_label ?? null}
                enteredByUser={detail.fmv_2018_entered_by_user}
                privacy={privacy}
                canEnter={detail.fmv_2018_applicable || fmvMissingDetail}
                splitOn={detail.fmv_2018_split ?? null}
                editSignal={fmvEditSignal}
                onChanged={onFmvChanged}
              />
            </div>
          )}
  </>
  );
};
