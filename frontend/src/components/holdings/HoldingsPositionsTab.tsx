import { EmptyState } from "../common/EmptyState";
import { InfoTip } from "../common/InfoTip";
import { LedgerTable } from "../common/LedgerTable";
import { TwoLineRow } from "../common/TwoLineRow";
import { QualityBadge } from "../common/QualityBadge";
import { Money } from "../money/Money";
import { HoldingFlags, HoldingGain, HoldingMark, HoldingNote, HoldingReturn, HoldingTitle, HoldingValue } from "./HoldingListParts";
import React, { useMemo } from "react";
import type { ColumnDef, Table } from "@tanstack/react-table";
import type { components } from "../../api/schema";
import { holdingTotals } from "../../lib/holdingsTotals";
import { pricesAsOfLabel } from "../../lib/istDate";
import { unmatchedBadgeLabel, unmatchedSectionTitle, unmatchedUnitVerb } from "../../lib/unmatched";
import { accountNameWithOwner } from "../../lib/pan";
import { Badge, Card, SegmentedControl, Select } from "../ui";
import { eventTypeLabel, instrumentKindLabel } from "../../lib/labels";

type HoldingDto = components["schemas"]["HoldingDto"];
type UnmatchedSaleDto = components["schemas"]["UnmatchedSaleDto"];
type HoldingsSummaryResponse = components["schemas"]["HoldingsSummaryResponse"];

const SORT_OPTIONS: ReadonlyArray<readonly [string, string]> = [
  ["", "Default order"],
  ["market_value:desc", "Market value (high to low)"],
  ["market_value:asc", "Market value (low to high)"],
  ["unrealized_gain:desc", "Unrealized P&L (high to low)"],
  ["unrealized_gain:asc", "Unrealized P&L (low to high)"],
  ["xirr_pct:desc", "XIRR (high to low)"],
  ["xirr_pct:asc", "XIRR (low to high)"],
  ["name:asc", "Holding (A–Z)"],
  ["name:desc", "Holding (Z–A)"],
];

export type PosFilter = "all" | "profit" | "loss" | "regular";

export const HoldingsPositionsTab: React.FC<{
  holdings: HoldingDto[];
  unmatchedSales: UnmatchedSaleDto[];
  selectedInstrumentId?: number | null;
  privacy: boolean;
  onSelectInstrument: (id: number | null) => void;
  posFilter: PosFilter;
  onPosFilter: (filter: PosFilter) => void;
  summary?: HoldingsSummaryResponse | null;
  ownerByAccount?: Map<number, string | null>;
}> = ({
  holdings,
  unmatchedSales,
  selectedInstrumentId = null,
  privacy,
  onSelectInstrument,
  posFilter,
  onPosFilter,
  summary = null,
  ownerByAccount = new Map(),
}) => {
  const accountName = (s: UnmatchedSaleDto): string =>
    accountNameWithOwner(s.account_label, ownerByAccount.get(s.account_id));
  const costTotals = useMemo(() => holdingTotals(holdings), [holdings]);
  const totalValue = costTotals.netWorth;
  const totalCost = costTotals.invested;
  const totalGain = costTotals.gain;
  const totalGainPct = costTotals.gainPct;
  const hasFdSnapshots = holdings.some((holding) =>
    holding.xirr_left_out_reasons?.includes("fd_snapshot_only")
  );
  const soldOutSales = useMemo(
    () => unmatchedSales.filter((s) => !s.still_held),
    [unmatchedSales]
  );
  const hasRegularPlans = useMemo(
    () => holdings.some((h) => h.plan_type === "regular"),
    [holdings]
  );
  const filteredHoldings = useMemo(() => {
    if (posFilter === "profit") {
      return holdings.filter((h) => h.unrealized_gain !== null && Number(h.unrealized_gain) > 0);
    }
    if (posFilter === "loss") {
      return holdings.filter((h) => h.unrealized_gain !== null && Number(h.unrealized_gain) < 0);
    }
    if (posFilter === "regular") {
      return holdings.filter((h) => h.plan_type === "regular");
    }
    return holdings;
  }, [holdings, posFilter]);

  const pricesAsOf = useMemo(
    () =>
      holdings.reduce<string | null>(
        (latest, h) => (h.price_date && (!latest || h.price_date > latest) ? h.price_date : latest),
        null
      ),
    [holdings]
  );
  const weightOf = (h: HoldingDto): number | null =>
    totalValue !== null && totalValue > 0 && h.market_value !== null
      ? (Number(h.market_value) / totalValue) * 100
      : null;
  const unmatchedNote = (h: HoldingDto, separator: string): string =>
    (h.unmatched_sales ?? [])
      .map((s) => `${s.units} units ${unmatchedUnitVerb([s])} on ${s.sell_date} (${accountName(s)}) — ${s.cause}`)
      .join(separator);

  const posColumns = useMemo<ColumnDef<HoldingDto, unknown>[]>(
    () => [
      {
        accessorKey: "name",
        header: "Holding",
        cell: ({ row }) => {
          const h = row.original;
          return (
            <div className="flex items-center gap-3">
              <HoldingMark holding={h} />
              <div className="min-w-0">
                <HoldingTitle holding={h} />
                <div className="mt-0.5 text-xs text-ink-muted">
                  <HoldingNote holding={h} privacy={privacy} weight={weightOf(h)} pricesAsOf={pricesAsOf} />
                </div>
                <HoldingFlags holding={h}>
                  {(h.unmatched_sales ?? []).length > 0 && (
                    <Badge tone="warning" title={unmatchedNote(h, "\n")} className="shrink-0">
                      {unmatchedBadgeLabel(h.unmatched_sales ?? [])}
                    </Badge>
                  )}
                </HoldingFlags>
                {h.pending_bonus_note && (
                  <div className="mt-0.5 text-xs text-warning leading-snug">{h.pending_bonus_note}</div>
                )}
              </div>
            </div>
          );
        },
      },
      {
        id: "xirr_pct",
        accessorFn: (r) => (r.xirr_pct !== null ? Number(r.xirr_pct) : -999),
        header: () => (
          <span className="inline-flex items-center gap-1">
            <span>XIRR a year</span>
            <InfoTip term="XIRR" />
          </span>
        ),
        cell: ({ row }) => <HoldingReturn holding={row.original} />,
      },
      {
        // Drawn under the value; here so the list can be sorted by it.
        id: "unrealized_gain",
        accessorFn: (r) => (r.unrealized_gain !== null ? Number(r.unrealized_gain) : -999999999),
        header: "Unrealized P&L",
      },
      {
        id: "market_value",
        accessorFn: (r) => (r.market_value !== null ? Number(r.market_value) : -1),
        header: "Market value",
        cell: ({ row }) => <HoldingValue holding={row.original} privacy={privacy} />,
      },
    ],
    [privacy, totalValue, ownerByAccount, pricesAsOf]
  );

  const totalFigures = (rows: HoldingDto[]) => {
    const totals = holdingTotals(rows);
    return (
      <div className="text-right tabular-nums">
        <div className="font-semibold text-ink">
          <Money value={totals.netWorth} privacy={privacy} />
        </div>
        <div className="mt-0.5 text-xs font-normal">
          <Money value={totals.gain} privacy={privacy} signed pct={totals.gainPct} />
        </div>
      </div>
    );
  };

  const sortControl = (table: Table<HoldingDto>, label: string) => {
    const current = table.getState().sorting[0];
    const value = current ? `${current.id}:${current.desc ? "desc" : "asc"}` : "";
    return (
      <div className="inline-flex items-center gap-1.5 text-sm text-ink-muted">
        <span>Sort</span>
        <Select
          label={label}
          size="sm"
          value={value}
          onValueChange={(next) => {
            const [id, dir] = next.split(":");
            table.setSorting(id ? [{ id, desc: dir === "desc" }] : []);
          }}
          options={SORT_OPTIONS.map(([v, l]) => ({ value: v, label: l }))}
        />
      </div>
    );
  };

  if (holdings.length === 0 && soldOutSales.length === 0) {
    return (
      <EmptyState title="No holdings yet">
        <p>
          Import a statement or add a transaction to see units, cost, value and returns here.
        </p>
      </EmptyState>
    );
  }

  return (
    <>
      <h2 className="sr-only">Positions</h2>
      {holdings.length > 0 && (
        <Card className="px-4 py-3 space-y-2 text-base">
          <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
            <div className="min-w-[130px]">
              <div className="text-xs label-case tracking-wider font-semibold text-ink-muted">
                Invested
              </div>
              <div className="text-lg font-semibold mt-0.5 flex flex-wrap items-center gap-1.5">
                <Money value={totalCost} privacy={privacy} />
                {summary && (
                  <QualityBadge
                    quality={summary.invested_quality}
                    subject="Holdings invested"
                    compact
                  />
                )}
              </div>
            </div>
            <div className="min-w-[130px]">
              <div className="text-xs label-case tracking-wider font-semibold text-ink-muted">
                Current Value
              </div>
              <div className="text-lg font-semibold mt-0.5 flex flex-wrap items-center gap-1.5">
                <Money value={totalValue} privacy={privacy} />
                {summary && (
                  <QualityBadge
                    quality={summary.market_value_quality}
                    subject="Holdings current value"
                    compact
                  />
                )}
              </div>
            </div>
            <div className="min-w-[180px]">
              <div className="text-xs label-case tracking-wider font-semibold text-ink-muted">
                Unrealized P&amp;L
              </div>
              <div className="text-lg font-semibold mt-0.5 flex flex-wrap items-center gap-1.5">
                <Money value={totalGain} privacy={privacy} signed showArrow pct={totalGainPct} />
                {summary && (
                  <QualityBadge
                    quality={summary.gain_quality}
                    subject="Holdings unrealized P&L"
                    compact
                  />
                )}
              </div>
            </div>
            <div className="min-w-[130px]">
              <div className="text-xs label-case tracking-wider font-semibold text-ink-muted">
                Positions
              </div>
              <div className="text-lg font-semibold mt-0.5">
                {holdings.length}{" "}
                <span className="text-sm font-normal text-ink-muted">
                  · click row
                </span>
              </div>
            </div>
          </div>
          {hasFdSnapshots && (
            <p className="text-sm text-ink-muted">
              Current Value includes fixed-deposit snapshot balances. Invested and Unrealized P&amp;L
              exclude them because snapshots have no transaction history.
            </p>
          )}
        </Card>
      )}

        <div className="flex flex-wrap items-center justify-between gap-2">
          <SegmentedControl
            label="Show holdings"
            value={posFilter}
            onValueChange={onPosFilter}
            items={(
              [
                ["all", "All"],
                ["profit", "In profit"],
                ["loss", "In loss"],
                ...(hasRegularPlans ? [["regular", "Regular plans"] as const] : []),
              ] as Array<[PosFilter, string]>
            ).map(([id, lbl]) => ({ value: id, label: lbl }))}
          />
        </div>

        <LedgerTable
          data={filteredHoldings}
          columns={posColumns}
          emptyMessage={
            holdings.length === 0
              ? "No holdings yet. Import a statement or add a transaction."
              : "No holdings match this filter."
          }
          getRowId={(r) => r.instrument_id}
          selectedRowId={selectedInstrumentId}
          numericColumnIds={["xirr_pct", "market_value"]}
          hiddenColumnIds={["unrealized_gain"]}
          stickyFirstColumn={false}
          onRowClick={(h) => onSelectInstrument(h.instrument_id)}
          renderToolbar={(_, table) => (
            <div className="hidden items-center gap-3 md:flex">
              {pricesAsOf && <span className="text-sm text-ink-muted">{pricesAsOfLabel(pricesAsOf)}</span>}
              {sortControl(table, "Sort the list by")}
            </div>
          )}
          footerRow={(rows) => {
            if (rows.length === 0) return undefined;
            return (
              <tr>
                <td>Total ({rows.length})</td>
                <td />
                <td className="num">{totalFigures(rows)}</td>
              </tr>
            );
          }}
          renderCards={(rows, table) => (
            <div className="space-y-2.5" data-testid="holdings-cards">
              <div className="flex flex-wrap items-center gap-2">
                {sortControl(table, "Sort holdings by")}
                <span className="ml-auto text-sm text-ink-muted">
                  {rows.length} of {holdings.length} holdings
                </span>
              </div>
              {pricesAsOf && <p className="text-xs text-ink-muted">{pricesAsOfLabel(pricesAsOf)}</p>}
              {rows.length === 0 ? (
                <Card className="p-4 text-base text-ink-muted leading-relaxed">
                  {holdings.length === 0
                    ? "No holdings yet. Import a statement or add a transaction."
                    : "No holdings match this filter."}
                </Card>
              ) : (
                <Card className="divide-y divide-rule overflow-hidden text-sm">
                  {rows.map((h) => {
                    const selected = selectedInstrumentId === h.instrument_id;
                    return (
                      <article
                        key={h.instrument_id}
                        data-selected={selected ? "true" : undefined}
                        onClick={() => onSelectInstrument(h.instrument_id)}
                        className={`cursor-pointer px-3 py-2.5 ${selected ? "bg-accent-soft" : ""}`}
                      >
                        <TwoLineRow
                          mark={<HoldingMark holding={h} />}
                          title={<HoldingTitle holding={h} onOpen={() => onSelectInstrument(h.instrument_id)} />}
                          value={<Money value={h.market_value} privacy={privacy} />}
                          note={
                            <HoldingNote holding={h} privacy={privacy} weight={weightOf(h)} pricesAsOf={pricesAsOf} />
                          }
                          subvalue={<HoldingGain holding={h} privacy={privacy} />}
                        >
                          <HoldingFlags holding={h} />
                          {(h.unmatched_sales ?? []).length > 0 && (
                            <div className="mt-0.5 text-xs text-warning leading-snug">
                              {unmatchedBadgeLabel(h.unmatched_sales ?? [])}: {unmatchedNote(h, " ")}
                            </div>
                          )}
                          {h.pending_bonus_note && (
                            <div className="mt-0.5 text-xs text-warning leading-snug">{h.pending_bonus_note}</div>
                          )}
                        </TwoLineRow>
                      </article>
                    );
                  })}
                  <div
                    className="flex items-center justify-between gap-3 bg-surface-sunken px-3 py-2.5"
                    data-testid="holdings-cards-total"
                  >
                    <div className="font-semibold text-ink">Total ({rows.length})</div>
                    {totalFigures(rows)}
                  </div>
                </Card>
              )}
            </div>
          )}
        />

      {soldOutSales.length > 0 && (
        <Card className="p-3.5 space-y-2">
          <div>
            <h3 className="text-base font-semibold text-ink">
              {unmatchedSectionTitle(soldOutSales)}
            </h3>
            <p className="text-sm text-ink-muted leading-snug">
              Sold-out instruments whose units have no earlier purchase on record. They are left
              out of positions, totals and allocation until the earlier purchase is added.
            </p>
          </div>
          <div className="border border-rule rounded-box overflow-x-auto" tabIndex={0}>
            <table className="cv-ledger-table cv-ledger-table-compact">
              <thead>
                <tr>
                  <th>Sold-out instrument</th>
                  <th>Date</th>
                  <th className="num">Units</th>
                  <th>Account</th>
                  <th>Why</th>
                </tr>
              </thead>
              <tbody>
                {soldOutSales.map((sale) => (
                  <tr
                    key={`${sale.event_id}-${sale.instrument_id}`}
                    className="cursor-pointer"
                    onClick={() => onSelectInstrument(sale.instrument_id)}
                  >
                    <td>
                      <div className="font-semibold">{sale.instrument_name}</div>
                      <div className="text-xs text-ink-muted font-mono-code">
                        {sale.isin || (sale.kind ? instrumentKindLabel(sale.kind) : "")}
                      </div>
                    </td>
                    <td>
                      <div className="font-mono-figure text-sm whitespace-nowrap">
                        {sale.sell_date}
                      </div>
                      <div className="text-2xs text-ink-muted">
                        {eventTypeLabel(sale.event_type)}
                      </div>
                    </td>
                    <td className="num">
                      {Number(sale.units).toLocaleString("en-IN", {
                        maximumFractionDigits: 4,
                      })}
                    </td>
                    <td className="text-sm">{accountName(sale)}</td>
                    <td className="text-xs text-ink-muted">{sale.cause}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </>
  );
};
