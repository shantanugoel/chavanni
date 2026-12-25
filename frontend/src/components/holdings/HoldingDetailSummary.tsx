import { Plus } from "../ui/icons";
import React, { useState } from "react";
import type { components } from "../../api/schema";
import { apiJson } from "../../lib/api";
import { QualityBadge } from "../common/QualityBadge";
import { Money, ReturnBadge } from "../money/Money";
import { unmatchedSectionTitle } from "../../lib/unmatched";
import { accountNameWithOwner } from "../../lib/pan";
import { Fmv2018Panel } from "./Fmv2018Panel";
import { SgbDetailsPanel } from "./SgbDetailsPanel";
import { TaxClassPanel } from "./TaxClassPanel";
import { Button, Callout } from "../ui";
import { eventTypeLabel } from "../../lib/labels";
import { isBalanceAsset } from "../../lib/manualAccounts";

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
  onSgbDetailsChanged,
  onTaxClassChanged,
  onFmvChanged,
  onQuickAddTransaction,
  ownerByAccount = new Map(),
}) => (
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
              {!isSoldOut && detail.holding.avg_cost !== null && !isBalanceAsset(detail.holding.kind) && (
                <div className="text-xs text-ink-muted">
                  <Money value={detail.holding.avg_cost} privacy={privacy} decimals={2} /> a unit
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



          {detail.holding.quality_note && (
            <div role="note">
              <Callout tone="info">{detail.holding.quality_note}</Callout>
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
                    {detail.holding.bonus_stripping_note}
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
