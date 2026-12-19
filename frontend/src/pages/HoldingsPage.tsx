import type { ColumnDef } from "@tanstack/react-table";
import { ChevronRight, Download, Pencil, Plus, Trash2, Upload } from "lucide-react";
import React, { useEffect, useMemo, useState } from "react";
import type { components } from "../api/schema";
import { InfoTip } from "../components/common/InfoTip";
import { LedgerTable } from "../components/common/LedgerTable";
import { QualityBadge } from "../components/common/QualityBadge";
import type { EventEditPayload } from "../components/holdings/HoldingsPanels";
import {
  beforeEpfTaxableStart,
  changedEventFields,
  eventEditHint,
  eventEditSavedMessage,
  eventFormValues,
  type EventFormValues,
} from "../lib/eventEdit";
import { Money, ReturnBadge } from "../components/money/Money";
import { ShortfallNotice } from "../components/common/ShortfallNotice";
import { ApiError, type Shortfall } from "../lib/api";
import { holdingTotals } from "../lib/holdingsTotals";
import { qualitySummaryText } from "../lib/quality";
import {
  unmatchedBadgeLabel,
  unmatchedSectionTitle,
  unmatchedUnitVerb,
} from "../lib/unmatched";
import { eventTypePillClass } from "./OverviewPage";
import NpsPanel from "../components/nps/NpsPanel";

type HoldingDto = components["schemas"]["HoldingDto"];
type LotDto = components["schemas"]["LotDto"];
type RecentEventDto = components["schemas"]["RecentEventDto"];
type UnmatchedSaleDto = components["schemas"]["UnmatchedSaleDto"];
type HoldingsSummaryResponse = components["schemas"]["HoldingsSummaryResponse"];

export interface HoldingsPageProps {
  holdings: HoldingDto[];
  lots: LotDto[];
  events: RecentEventDto[];
  unmatchedSales: UnmatchedSaleDto[];
  selectedPan?: string;
  selectedInstrumentId?: number | null;
  privacy: boolean;
  onSelectInstrument: (id: number | null) => void;
  onOpenManualPanel: () => void;
  onOpenInbox: () => void;
  onEditEvent: (eventId: number, payload: EventEditPayload) => Promise<void>;
  onDeleteEvent: (eventId: number, confirmShortfall?: boolean) => Promise<void>;
  onBulkDeleteEvents: (eventIds: number[], confirmShortfall?: boolean) => Promise<void>;
  onRemoveInstrument: (instrumentId: number, ignoreFutureImports: boolean) => Promise<void>;
  summary?: HoldingsSummaryResponse | null;
  onDataChanged?: () => Promise<void>;
}

const EDIT_EVENT_TYPES = [
  "OPENING_LOT",
  "BUY",
  "SELL",
  "SWITCH_IN",
  "SWITCH_OUT",
  "REDEMPTION",
  "DIVIDEND",
  "DIVIDEND_REINVEST",
  "INTEREST",
  "CONTRIBUTION",
  "WITHDRAWAL",
  "TRANSFER_IN",
  "TRANSFER_OUT",
  "SGB_ISSUE",
  "RSU_VEST",
];

type PosFilter = "all" | "profit" | "loss" | "regular";

type EvFilter = "all" | "buys" | "sells" | "income" | "other";

export const HoldingsPage: React.FC<HoldingsPageProps> = ({
  holdings,
  lots,
  events,
  unmatchedSales,
  selectedPan,
  selectedInstrumentId = null,
  privacy,
  onSelectInstrument,
  onOpenManualPanel,
  onOpenInbox,
  onEditEvent,
  onDeleteEvent,
  onBulkDeleteEvents,
  summary = null,
  onDataChanged,
}) => {
  const [subTab, setSubTab] = useState<"positions" | "lots" | "events">("positions");
  const [posFilter, setPosFilter] = useState<PosFilter>("all");
  const [evFilter, setEvFilter] = useState<EvFilter>("all");
  const [selectedEventIds, setSelectedEventIds] = useState<Set<number>>(() => new Set());
  const [editingEv, setEditingEv] = useState<RecentEventDto | null>(null);
  const [editDraft, setEditDraft] = useState<EventFormValues>({
    event_type: "BUY",
    trade_date: "",
    quantity: "",
    price: "",
    amount: "",
    fees: "0",
    employee_amount: "",
    employer_amount: "",
    taxable_corpus: "",
  });
  const [confirmDeleteEvId, setConfirmDeleteEvId] = useState<number | null>(null);
  const [confirmBulkDelete, setConfirmBulkDelete] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [actionErr, setActionErr] = useState<string | null>(null);
  const [actionMsg, setActionMsg] = useState<string | null>(null);
  const [editShortfall, setEditShortfall] = useState<{
    shortfalls: Shortfall[];
    message: string;
    eventId: number;
  } | null>(null);
  const [deleteShortfall, setDeleteShortfall] = useState<{
    shortfalls: Shortfall[];
    message: string;
    eventId?: number;
    eventIds?: number[];
  } | null>(null);

  // Any change to the edit form while a shortfall notice is open clears the notice, so
  // confirming always sends the values currently in the form.
  useEffect(() => {
    setEditShortfall(null);
  }, [editDraft]);

  // Leaving the events tab clears its edit form and stale errors/messages from that form.
  useEffect(() => {
    setEditingEv(null);
    setEditShortfall(null);
    setDeleteShortfall(null);
    setActionErr(null);
    setConfirmDeleteEvId(null);
    setConfirmBulkDelete(false);
  }, [subTab]);

  // One shared rule with Overview/portfolio_totals(): invested and P&L cover only priced
  // holdings with a known cost; unpriced holdings are counted once as "no price".
  const costTotals = useMemo(() => holdingTotals(holdings), [holdings]);
  const totalValue = costTotals.netWorth;
  const totalCost = costTotals.invested;
  const totalGain = costTotals.gain;
  const totalGainPct = costTotals.gainPct;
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

  const filteredTotals = useMemo(() => holdingTotals(filteredHoldings), [filteredHoldings]);

  const filteredEvents = useMemo(() => {
    if (evFilter === "all") return events;
    return events.filter((e) => {
      const t = e.event_type.toUpperCase();
      if (evFilter === "buys") return t === "BUY" || t === "SWITCH_IN" || t === "OPENING_LOT" || t === "SGB_ISSUE" || t === "RSU_VEST";
      if (evFilter === "sells") return t === "SELL" || t === "SWITCH_OUT" || t === "REDEMPTION";
      if (evFilter === "income") return t === "DIVIDEND" || t === "DIVIDEND_REINVEST" || t === "INTEREST";
      return !["BUY", "SWITCH_IN", "OPENING_LOT", "SGB_ISSUE", "RSU_VEST", "SELL", "SWITCH_OUT", "REDEMPTION", "DIVIDEND", "DIVIDEND_REINVEST", "INTEREST"].includes(t);
    });
  }, [events, evFilter]);

  const posColumns = useMemo<ColumnDef<HoldingDto, unknown>[]>(
    () => [
      {
        accessorKey: "name",
        header: "Holding",
        cell: ({ row }) => {
          const h = row.original;
          const unmatchedSales = h.unmatched_sales ?? [];
          return (
            <div className="min-w-[165px]">
              <div className="font-semibold text-[var(--cv-ink)] flex items-center gap-1.5">
                <span className="truncate max-w-[215px]">{h.name}</span>
                {h.nps_details?.locked && (
                  <span className="px-1.5 py-0.5 rounded-[4px] text-[10px] font-semibold border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-sunken)] text-[var(--cv-ink-muted)] shrink-0">
                    Locked
                  </span>
                )}
                {h.plan_type === "regular" && (
                  <span className="px-1.5 py-0.5 rounded-[4px] text-[10px] font-semibold border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] shrink-0">
                    Regular
                  </span>
                )}
                {unmatchedSales.length > 0 && (
                  <span
                    title={unmatchedSales
                      .map(
                        (s) =>
                          `${s.units} units ${unmatchedUnitVerb([s])} on ${s.sell_date} (${s.account_label}) — ${s.cause}`
                      )
                      .join("\n")}
                    className="px-1.5 py-0.5 rounded-[4px] text-[10px] font-semibold border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] shrink-0"
                  >
                    {unmatchedBadgeLabel(unmatchedSales)}
                  </span>
                )}
                <QualityBadge quality={h.quality} subject={h.name} compact />
              </div>
              <div className="text-[11px] text-[var(--cv-ink-muted)] font-mono-code">
                {h.isin || h.ticker || h.kind.toUpperCase()}
                {h.sub_category ? ` · ${h.sub_category}` : ""}
              </div>
              {h.pending_bonus_note && (
                <div className="text-[10.5px] text-[var(--cv-warning)] leading-snug mt-0.5">
                  {h.pending_bonus_note}
                </div>
              )}
            </div>
          );
        },
      },
      {
        id: "weight",
        accessorFn: (r) =>
          totalValue !== null && totalValue > 0 && r.market_value !== null
            ? (Number(r.market_value) / totalValue) * 100
            : -1,
        header: "Weight",
        cell: ({ row }) => {
          if (totalValue === null || totalValue <= 0 || row.original.market_value === null) {
            return (
              <span className="text-[var(--cv-ink-muted)]" title={row.original.market_value === null ? "Needs a price: share unavailable" : "The total value is ₹0"}>
                —
              </span>
            );
          }
          const wt = (Number(row.original.market_value) / totalValue) * 100;
          return (
            <div className="inline-flex items-center justify-end gap-1.5">
              <div className="w-6 h-1.5 rounded-full bg-[var(--cv-surface-sunken)] overflow-hidden hidden min-[1400px]:block">
                <div
                  className="h-full rounded-full bg-[var(--cv-accent)]"
                  style={{ width: `${Math.min(100, wt * 4)}%` }}
                />
              </div>
              <span className="text-[12px] font-medium w-10 text-right">{wt.toFixed(1)}%</span>
            </div>
          );
        },
      },
      {
        id: "units",
        accessorFn: (r) => Number(r.units),
        header: "Units",
        cell: ({ row }) =>
          row.original.kind === "epf" || row.original.kind === "ppf"
            ? "—"
            : Number(row.original.units).toLocaleString("en-IN", {
                minimumFractionDigits: 2,
                maximumFractionDigits: 3,
              }),
      },
      {
        id: "avg_cost",
        accessorFn: (r) => (r.avg_cost !== null ? Number(r.avg_cost) : -1),
        header: "Avg cost",
        cell: ({ row }) =>
          row.original.kind === "epf" || row.original.kind === "ppf" || row.original.avg_cost === null ? (
            <span className="text-[var(--cv-ink-muted)]">—</span>
          ) : (
            <Money value={row.original.avg_cost} privacy={privacy} decimals={2} />
          ),
      },
      {
        id: "latest_price",
        accessorFn: (r) => (r.latest_price !== null ? Number(r.latest_price) : -1),
        header: "Price / NAV",
        cell: ({ row }) =>
          row.original.kind === "epf" || row.original.kind === "ppf" ? (
            <span className="text-[var(--cv-ink-muted)]">—</span>
          ) : (
            <div>
              <Money value={row.original.latest_price} privacy={privacy} decimals={2} />
              {row.original.price_date && (
                <div className="text-[10px] text-[var(--cv-ink-muted)]">
                  {row.original.price_date}
                </div>
              )}
            </div>
          ),
      },
      {
        id: "cost_basis",
        accessorFn: (r) => (r.cost_basis !== null ? Number(r.cost_basis) : -1),
        header: "Invested",
        cell: ({ row }) => {
          const h = row.original;
          return (
            <span className="inline-flex flex-col items-end">
              <Money value={h.cost_basis} privacy={privacy} />
              {Number(h.bonus_stripping_adjustment ?? "0") > 0 && (
                <span
                  className="text-[10px] text-[var(--cv-ink-muted)]"
                  title={h.bonus_stripping_note ?? "Bonus-stripping adjustment added to tax cost"}
                >
                  +<Money value={h.bonus_stripping_adjustment} privacy={privacy} decimals={2} /> tax
                  adjustment
                </span>
              )}
            </span>
          );
        },
      },
      {
        id: "market_value",
        accessorFn: (r) => (r.market_value !== null ? Number(r.market_value) : -1),
        header: "Market value",
        cell: ({ row }) => (
          <span className="font-semibold">
            <Money value={row.original.market_value} privacy={privacy} />
          </span>
        ),
      },
      {
        id: "unrealized_gain",
        accessorFn: (r) => (r.unrealized_gain !== null ? Number(r.unrealized_gain) : -999999999),
        header: "Unrealized P&L",
        cell: ({ row }) =>
          row.original.cost_basis === null || row.original.market_value === null ? (
            <span
              className="text-[var(--cv-ink-muted)]"
              title={
                row.original.market_value === null
                  ? "Needs a price: not guessed"
                  : "Needs the cost: not guessed"
              }
            >
              —
            </span>
          ) : (
          <Money
            value={row.original.unrealized_gain}
            privacy={privacy}
            signed
            showArrow
            pct={row.original.unrealized_gain_pct}
          />
          ),
      },
      {
        id: "xirr_pct",
        accessorFn: (r) => (r.xirr_pct !== null ? Number(r.xirr_pct) : -999),
        header: () => (
          <span className="inline-flex items-center gap-1">
            <span>XIRR</span>
            <InfoTip term="XIRR" />
          </span>
        ),
        cell: ({ row }) => (
          <div className="inline-flex items-center justify-end gap-1.5">
            <ReturnBadge
              kind="XIRR"
              ratePct={row.original.xirr_pct}
              annualised={row.original.xirr_annualised}
              leftOutNote={row.original.xirr_note}
              compact
            />
            <ChevronRight className="w-3.5 h-3.5 text-[var(--cv-ink-muted)]" />
          </div>
        ),
      },
    ],
    [privacy, totalValue]
  );

  const lotColumns = useMemo<ColumnDef<LotDto, unknown>[]>(
    () => [
      {
        id: "acq_date",
        accessorFn: (r) => r.acq_date ?? r.recorded_on ?? "",
        header: "Acq date",
        cell: ({ row }) =>
          row.original.acq_date ?? (
            <span>
              <span className="text-[var(--cv-ink-muted)]">Unknown</span>
              {row.original.recorded_on && (
                <span className="block text-[10.5px] text-[var(--cv-ink-muted)]">
                  held by {row.original.recorded_on}
                </span>
              )}
            </span>
          ),
      },
      {
        accessorKey: "instrument_name",
        header: "Instrument",
        cell: ({ row }) => (
          <span className="font-semibold flex flex-wrap items-center gap-1.5 max-w-[240px]">
            <span className="truncate">{row.original.instrument_name}</span>
            <QualityBadge
              quality={row.original.quality}
              subject={`${row.original.instrument_name} lot`}
              compact
            />
          </span>
        ),
      },
      { accessorKey: "account_label", header: "Account" },
      {
        id: "remaining_units",
        accessorFn: (r) => Number(r.remaining_units),
        header: "Open units",
        cell: ({ row }) => Number(row.original.remaining_units).toFixed(3),
      },
      {
        id: "remaining_cost",
        accessorFn: (r) => (r.remaining_cost !== null ? Number(r.remaining_cost) : -1),
        header: "Cost basis",
        cell: ({ row }) =>
          row.original.remaining_cost === null ? (
            <span className="text-[var(--cv-ink-muted)]">—</span>
          ) : (
            <Money value={row.original.remaining_cost} privacy={privacy} />
          ),
      },
      {
        id: "market_value",
        accessorFn: (r) => (r.market_value !== null ? Number(r.market_value) : -1),
        header: "Market value",
        cell: ({ row }) => <Money value={row.original.market_value} privacy={privacy} />,
      },
      {
        id: "holding_days",
        accessorFn: (r) => r.holding_days ?? -1,
        header: "Term",
        cell: ({ row }) =>
          row.original.term_status === null ? (
            <span
              className="text-[11px] text-[var(--cv-ink-muted)]"
              title={row.original.rule_note ? "Needs a price and a known cost" : "Needs the purchase date"}
            >
              Unknown
            </span>
          ) : (
            <span
              className={`px-1.5 py-0.5 text-[11px] font-semibold rounded-[4px] border whitespace-nowrap ${
                row.original.term_status === "LTCG"
                  ? "border-[var(--cv-gain)]/40 bg-[var(--cv-gain-soft)] text-[var(--cv-gain)]"
                  : "border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[var(--cv-ink-muted)]"
              }`}
            >
              {row.original.term_status} · {row.original.holding_days}d
            </span>
          ),
      },
    ],
    [privacy]
  );

  const eventColumns = useMemo<ColumnDef<RecentEventDto, unknown>[]>(
    () => [
      {
        id: "select",
        header: "Sel",
        enableSorting: false,
        cell: ({ row }) => {
          const id = row.original.id;
          const checked = selectedEventIds.has(id);
          return (
            <input
              type="checkbox"
              aria-label={`Select transaction ${id}`}
              checked={checked}
              onClick={(e) => e.stopPropagation()}
              onChange={(e) => {
                setSelectedEventIds((prev) => {
                  const next = new Set(prev);
                  if (e.target.checked) next.add(id);
                  else next.delete(id);
                  return next;
                });
              }}
            />
          );
        },
      },
      {
        accessorKey: "trade_date",
        header: "Date",
        cell: ({ row }) => (
          <span className="font-mono-code text-[12px] whitespace-nowrap">
            {row.original.trade_date}
          </span>
        ),
      },
      {
        accessorKey: "event_type",
        header: "Event",
        cell: ({ row }) => {
          const ev = row.original;
          const alreadyCounted =
            ev.event_type === "OPENING_LOT" &&
            ev.statement_units != null &&
            Number(ev.quantity) === 0;
          if (alreadyCounted) {
            return (
              <span className="px-1.5 py-0.5 text-[10px] font-semibold rounded-[4px] border whitespace-nowrap border-[var(--cv-rule-strong)] bg-[var(--cv-surface-sunken)] text-[var(--cv-ink-muted)]">
                Already counted
              </span>
            );
          }
          return (
            <span
              className={`px-1.5 py-0.5 text-[10px] font-semibold rounded-[4px] border whitespace-nowrap ${eventTypePillClass(
                ev.event_type
              )}`}
            >
              {ev.event_type}
            </span>
          );
        },
      },
      {
        accessorKey: "instrument_name",
        header: "Instrument",
        cell: ({ row }) => <span className="font-semibold">{row.original.instrument_name}</span>,
      },
      { accessorKey: "account_label", header: "Account" },
      {
        id: "quantity",
        accessorFn: (r) => Number(r.quantity),
        header: "Units",
        cell: ({ row }) => (
          <span className="inline-flex flex-col items-end">
            <span>{Number(row.original.quantity).toFixed(4)}</span>
            {row.original.statement_note && (
              <span className="text-[10px] text-[var(--cv-ink-muted)] text-right max-w-[180px] whitespace-normal leading-tight">
                {row.original.statement_note}
              </span>
            )}
          </span>
        ),
      },
      {
        id: "price",
        accessorFn: (r) => Number(r.price),
        header: "Price",
        cell: ({ row }) => <Money value={row.original.price} privacy={privacy} decimals={2} />,
      },
      {
        id: "amount",
        accessorFn: (r) => Number(r.amount),
        header: "Amount",
        cell: ({ row }) => {
          const ev = row.original;
          const statementOpening =
            ev.event_type === "OPENING_LOT" && ev.statement_units != null;
          const addedUnits = Number(ev.quantity);
          const statementUnits = Number(ev.statement_units ?? "0");
          const alreadyCounted = statementOpening && addedUnits === 0;
          const partlyAdded =
            statementOpening && addedUnits > 0 && addedUnits < statementUnits;
          return (
          <span className="inline-flex flex-col items-end gap-0.5">
            {alreadyCounted ? (
              <span className="text-[var(--cv-ink-muted)]">—</span>
            ) : ev.cost_known || partlyAdded ? (
              <Money value={ev.amount} privacy={privacy} decimals={2} />
            ) : (
              <span className="text-[var(--cv-ink-muted)]">—</span>
            )}
            <QualityBadge
              quality={row.original.quality}
              subject={`${ev.event_type} ${ev.instrument_name} on ${ev.trade_date}`}
              compact
            />
          </span>
          );
        },
      },
      { accessorKey: "source_kind", header: "Source" },
      {
        id: "ev_actions",
        header: "Actions",
        enableSorting: false,
        cell: ({ row }) => {
          const ev = row.original;
          if (confirmDeleteEvId === ev.id) {
            return (
              <span
                className="inline-flex items-center gap-1 text-[11px]"
                onClick={(e) => e.stopPropagation()}
              >
                <button
                  type="button"
                  disabled={actionBusy}
                  onClick={async () => {
                    setActionBusy(true);
                    setActionErr(null);
                    setDeleteShortfall(null);
                    try {
                      await onDeleteEvent(ev.id);
                      setConfirmDeleteEvId(null);
                      setSelectedEventIds((prev) => {
                        const next = new Set(prev);
                        next.delete(ev.id);
                        return next;
                      });
                      setActionMsg(`Deleted transaction #${ev.id}.`);
                    } catch (err) {
                      if (
                        err instanceof ApiError &&
                        err.status === 409 &&
                        err.shortfalls.length > 0
                      ) {
                        setConfirmDeleteEvId(null);
                        setDeleteShortfall({
                          shortfalls: err.shortfalls,
                          message: err.message,
                          eventId: ev.id,
                        });
                      } else {
                        setActionErr(
                          err instanceof Error ? err.message : "Failed to delete transaction"
                        );
                      }
                    } finally {
                      setActionBusy(false);
                    }
                  }}
                  className="px-1.5 py-0.5 rounded-[4px] bg-[var(--cv-error)] text-white font-semibold"
                >
                  Confirm
                </button>
                <button
                  type="button"
                  onClick={() => setConfirmDeleteEvId(null)}
                  className="px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-rule)]"
                >
                  Cancel
                </button>
              </span>
            );
          }
          return (
            <span
              className="inline-flex items-center gap-1.5"
              onClick={(e) => e.stopPropagation()}
            >
              <button
                type="button"
                aria-label={`Edit event ${ev.id}`}
                title="Edit transaction"
                onClick={() => {
                  setConfirmDeleteEvId(null);
                  setActionErr(null);
                  setActionMsg(null);
                  setEditShortfall(null);
                  setDeleteShortfall(null);
                  setEditingEv(ev);
                  setEditDraft(eventFormValues(ev));
                }}
                className="p-1 rounded-[4px] border border-[var(--cv-rule)] text-[var(--cv-ink-muted)] hover:text-[var(--cv-accent)] hover:border-[var(--cv-accent)]"
              >
                <Pencil className="w-3 h-3" />
              </button>
              <button
                type="button"
                aria-label={`Delete event ${ev.id}`}
                title="Delete transaction"
                onClick={() => {
                  setEditingEv(null);
                  setActionErr(null);
                  setActionMsg(null);
                  setConfirmDeleteEvId(ev.id);
                }}
                className="p-1 rounded-[4px] border border-[var(--cv-rule)] text-[var(--cv-ink-muted)] hover:text-[var(--cv-loss)] hover:border-[var(--cv-loss)]"
              >
                <Trash2 className="w-3 h-3" />
              </button>
            </span>
          );
        },
      },
    ],
    [privacy, selectedEventIds, confirmDeleteEvId, actionBusy, onDeleteEvent]
  );
  const editHint = editingEv
    ? eventEditHint(eventFormValues(editingEv), editDraft)
    : null;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-1 border border-[var(--cv-rule)] rounded-[8px] bg-[var(--cv-surface-raised)] p-1 shadow-[var(--cv-shadow-card)]">
          {(["positions", "lots", "events"] as const).map((t) => (
            <button
              key={t}
              type="button"
              onClick={() => setSubTab(t)}
              className={`px-3 py-1 rounded-[6px] text-[13px] transition-colors ${
                subTab === t
                  ? "bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold"
                  : "text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
              }`}
            >
              {t === "positions"
                ? `Positions (${holdings.length})`
                : t === "lots"
                ? `Open lots (${lots.length})`
                : `Ledger events (${events.length})`}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={onOpenManualPanel}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[6px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] text-[13px] font-semibold transition-colors"
          >
            <Plus className="w-3.5 h-3.5" />
            <span>Add transaction / asset</span>
          </button>
          <button
            type="button"
            onClick={onOpenInbox}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[6px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] text-[13px] hover:border-[var(--cv-accent)]"
          >
            <Upload className="w-3.5 h-3.5" />
            <span>Import CAS / Excel</span>
          </button>
          <a
            href="/api/export/ledger.zip"
            download="chavanni_ledger.zip"
            title="Complete importable ledger archive: portfolio, history, corporate actions, tax-class choices and settings"
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[6px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] text-[13px] hover:border-[var(--cv-accent)]"
          >
            <Download className="w-3.5 h-3.5" />
            <span>Full ledger archive</span>
          </a>
          <a
            href={
              selectedPan
                ? `/api/export/ledger.csv?pan_id=${encodeURIComponent(selectedPan)}`
                : "/api/export/ledger.csv"
            }
            download="chavanni_ledger.csv"
            title="Current ledger events as CSV"
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[6px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] text-[13px] hover:border-[var(--cv-accent)]"
          >
            <Download className="w-3.5 h-3.5" />
            <span>Export CSV</span>
          </a>
        </div>
        <div className="w-full text-[11.5px] text-[var(--cv-ink-muted)] leading-relaxed">
          Export CSV is a spreadsheet copy only: it leaves out corporate actions, tax-class
          choices, settings and undo history, and cannot be imported. To move your data, use{" "}
          <span className="font-semibold text-[var(--cv-ink)]">Export → Full ledger archive</span>.
        </div>
      </div>

      <NpsPanel privacy={privacy} selectedPan={selectedPan} onChanged={onDataChanged} />

      {/* Scope Totals Ribbon */}
      {subTab === "positions" && holdings.length > 0 && (
        <div className="cv-card px-4 py-3 space-y-2 text-[13px]">
          <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
            <div className="min-w-[130px]">
              <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
                Invested
              </div>
              <div className="text-[16px] font-semibold mt-0.5 flex flex-wrap items-center gap-1.5">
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
              <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
                Current Value
              </div>
              <div className="text-[16px] font-semibold mt-0.5 flex flex-wrap items-center gap-1.5">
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
              <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
                Unrealized P&amp;L
              </div>
              <div className="text-[16px] font-semibold mt-0.5 flex flex-wrap items-center gap-1.5">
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
              <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
                Positions
              </div>
              <div className="text-[16px] font-semibold mt-0.5">
                {holdings.length}{" "}
                <span className="text-[12px] font-normal text-[var(--cv-ink-muted)]">
                  · click row
                </span>
              </div>
            </div>
          </div>
          {summary &&
            [summary.invested_quality, summary.market_value_quality, summary.gain_quality]
              .filter((q) => q.state !== "exact" && (q.reasons?.length ?? 0) > 0)
              .map((q, idx) => (
                <div
                  key={`${q.state}-${idx}`}
                  className="text-[11.5px] text-[var(--cv-warning)] leading-relaxed border-t border-[var(--cv-rule)] pt-2"
                >
                  {qualitySummaryText(q, privacy)}
                </div>
              ))}
        </div>
      )}

      {actionMsg && (
        <div
          role="status"
          className="p-2.5 rounded-[6px] border border-[var(--cv-gain)] bg-[var(--cv-gain-soft)] text-[var(--cv-gain)] text-[13px] font-semibold"
        >
          {actionMsg}
        </div>
      )}
      {actionErr && (
        <div
          role="alert"
          className="p-2.5 rounded-[6px] border border-[var(--cv-error)] bg-[var(--cv-error-soft)] text-[var(--cv-error)] text-[13px]"
        >
          {actionErr}
        </div>
      )}
      {deleteShortfall && (
        <ShortfallNotice
          shortfalls={deleteShortfall.shortfalls}
          message={deleteShortfall.message}
          busy={actionBusy}
          confirmLabel="Delete anyway"
          onConfirm={async () => {
            setActionBusy(true);
            setActionErr(null);
            try {
              if (deleteShortfall.eventId !== undefined) {
                await onDeleteEvent(deleteShortfall.eventId, true);
                setSelectedEventIds((prev) => {
                  const next = new Set(prev);
                  next.delete(deleteShortfall.eventId as number);
                  return next;
                });
                setActionMsg(`Deleted transaction #${deleteShortfall.eventId}.`);
              } else {
                const ids = deleteShortfall.eventIds ?? [];
                await onBulkDeleteEvents(ids, true);
                setSelectedEventIds(new Set());
                setConfirmBulkDelete(false);
                setActionMsg(`Deleted ${ids.length} selected transaction(s).`);
              }
              setDeleteShortfall(null);
            } catch (err) {
              setActionErr(
                err instanceof Error ? err.message : "Failed to delete transaction"
              );
            } finally {
              setActionBusy(false);
            }
          }}
          onCancel={() => setDeleteShortfall(null)}
        />
      )}

      {subTab === "positions" && (
        <LedgerTable
          data={filteredHoldings}
          columns={posColumns}
          getRowId={(r) => r.instrument_id}
          selectedRowId={selectedInstrumentId}
          numericColumnIds={[
            "weight",
            "units",
            "avg_cost",
            "latest_price",
            "cost_basis",
            "market_value",
            "unrealized_gain",
            "xirr_pct",
          ]}
          onRowClick={(h) => onSelectInstrument(h.instrument_id)}
          renderToolbar={() => (
            <div className="inline-flex items-center border border-[var(--cv-rule)] rounded-[6px] bg-[var(--cv-surface-raised)] p-0.5 text-[12px]">
              {(
                [
                  ["all", "All"],
                  ["profit", "In profit"],
                  ["loss", "In loss"],
                  ...(hasRegularPlans ? [["regular", "Regular plans"] as const] : []),
                ] as Array<[PosFilter, string]>
              ).map(([id, lbl]) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => setPosFilter(id)}
                  className={`px-2.5 py-1 rounded-[4px] transition-colors ${
                    posFilter === id
                      ? "bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold"
                      : "text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
                  }`}
                >
                  {lbl}
                </button>
              ))}
            </div>
          )}
          footerRow={
            filteredHoldings.length > 0 ? (
              <>
                <tr>
                  <td>Total ({filteredHoldings.length})</td>
                  <td className="num">
                    {posFilter === "all" && (filteredTotals.netWorth ?? 0) > 0 ? "100.0%" : "—"}
                  </td>
                  <td className="num">—</td>
                  <td className="num">—</td>
                  <td className="num">—</td>
                  <td className="num">
                    <Money value={filteredTotals.invested} privacy={privacy} />
                  </td>
                  <td className="num">
                    <Money value={filteredTotals.netWorth} privacy={privacy} />
                  </td>
                  <td className="num">
                    <Money
                      value={filteredTotals.gain}
                      privacy={privacy}
                      signed
                      showArrow
                      pct={filteredTotals.gainPct}
                    />
                  </td>
                  <td className="num">—</td>
                </tr>

              </>
            ) : undefined
          }
        />
      )}

      {subTab === "positions" && soldOutSales.length > 0 && (
        <div className="cv-card p-3.5 space-y-2">
          <div>
            <h3 className="text-[13px] font-semibold text-[var(--cv-ink)]">
              {unmatchedSectionTitle(soldOutSales)}
            </h3>
            <p className="text-[11.5px] text-[var(--cv-ink-muted)] leading-snug">
              Sold-out instruments whose units have no earlier purchase on record. They are left
              out of positions, totals and allocation until the earlier purchase is added.
            </p>
          </div>
          <div className="border border-[var(--cv-rule)] rounded-[6px] overflow-x-auto">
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
                      <div className="text-[10.5px] text-[var(--cv-ink-muted)] font-mono-code">
                        {sale.isin || sale.kind?.toUpperCase() || ""}
                      </div>
                    </td>
                    <td>
                      <div className="font-mono-code text-[11.5px] whitespace-nowrap">
                        {sale.sell_date}
                      </div>
                      <div className="text-[10px] text-[var(--cv-ink-muted)]">
                        {sale.event_type}
                      </div>
                    </td>
                    <td className="num">
                      {Number(sale.units).toLocaleString("en-IN", {
                        maximumFractionDigits: 4,
                      })}
                    </td>
                    <td className="text-[11.5px]">{sale.account_label}</td>
                    <td className="text-[11px] text-[var(--cv-ink-muted)]">{sale.cause}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {subTab === "lots" && (
        <LedgerTable
          data={lots}
          columns={lotColumns}
          getRowId={(r) => r.lot_id}
          selectedRowId={null}
          numericColumnIds={["remaining_units", "remaining_cost", "market_value", "holding_days"]}
          onRowClick={(l) => onSelectInstrument(l.instrument_id)}
        />
      )}

      {subTab === "events" && (
        <div className="space-y-3">
          {editingEv && (
            <form
              noValidate
              onSubmit={async (e) => {
                e.preventDefault();
                setActionBusy(true);
                setActionErr(null);
                setEditShortfall(null);
                const original = eventFormValues(editingEv);
                const payload = changedEventFields(original, editDraft);
                try {
                  await onEditEvent(editingEv.id, payload);
                  setActionMsg(
                    eventEditSavedMessage(
                      original,
                      editDraft,
                      editingEv.id,
                      editingEv.instrument_name
                    )
                  );
                  setEditingEv(null);
                } catch (err) {
                  if (err instanceof ApiError && err.status === 409 && err.shortfalls.length > 0) {
                    setEditShortfall({
                      shortfalls: err.shortfalls,
                      message: err.message,
                      eventId: editingEv.id,
                    });
                  } else {
                    setActionErr(
                      err instanceof Error ? err.message : "Failed to update transaction"
                    );
                  }
                } finally {
                  setActionBusy(false);
                }
              }}
              className="cv-card p-3.5 border-[var(--cv-accent)] space-y-2.5 text-[13px]"
            >
              <div className="font-semibold">
                Edit transaction #{editingEv.id} · {editingEv.instrument_name}
              </div>
              {editingEv.quality && (
                <div className="flex flex-wrap items-center gap-2 text-[12px]">
                  <QualityBadge quality={editingEv.quality} subject="Transaction" compact />
                  <span className="text-[var(--cv-ink-muted)]">
                    Changing the amount here does not mark it as known.
                  </span>
                </div>
              )}
              <div className="grid grid-cols-2 md:grid-cols-6 gap-2">
                <label className="block space-y-0.5">
                  <span className="block text-[11px] text-[var(--cv-ink-muted)]">Event type</span>
                  <select
                    value={editDraft.event_type}
                    onChange={(e) => setEditDraft({ ...editDraft, event_type: e.target.value })}
                    className="w-full px-2 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[12px]"
                  >
                    {EDIT_EVENT_TYPES.map((t) => (
                      <option key={t} value={t}>
                        {t}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="block space-y-0.5">
                  <span className="block text-[11px] text-[var(--cv-ink-muted)]">Trade date</span>
                  <input
                    type="date"
                    required
                    value={editDraft.trade_date}
                    onChange={(e) => setEditDraft({ ...editDraft, trade_date: e.target.value })}
                    className="w-full px-2 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[12px]"
                  />
                </label>
                <label className="block space-y-0.5">
                  <span className="block text-[11px] text-[var(--cv-ink-muted)]">Units</span>
                  <input
                    type="text"
                    required
                    placeholder="Units"
                    value={editDraft.quantity}
                    onChange={(e) => setEditDraft({ ...editDraft, quantity: e.target.value })}
                    className="w-full px-2 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[12px]"
                  />
                </label>
                <label className="block space-y-0.5">
                  <span className="block text-[11px] text-[var(--cv-ink-muted)]">Price</span>
                  <input
                    type="text"
                    required
                    placeholder="Price"
                    value={editDraft.price}
                    onChange={(e) => setEditDraft({ ...editDraft, price: e.target.value })}
                    className="w-full px-2 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[12px]"
                  />
                </label>
                <label className="block space-y-0.5">
                  <span className="block text-[11px] text-[var(--cv-ink-muted)]">Amount</span>
                  <input
                    type="text"
                    required
                    placeholder="Amount"
                    value={editDraft.amount}
                    onChange={(e) => setEditDraft({ ...editDraft, amount: e.target.value })}
                    className="w-full px-2 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[12px]"
                  />
                </label>
                <label className="block space-y-0.5">
                  <span className="block text-[11px] text-[var(--cv-ink-muted)]">Fees</span>
                  <input
                    type="text"
                    required
                    placeholder="Fees"
                    value={editDraft.fees}
                    onChange={(e) => setEditDraft({ ...editDraft, fees: e.target.value })}
                    className="w-full px-2 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[12px]"
                  />
                </label>
                {editingEv.instrument_kind === "epf" && editDraft.event_type === "CONTRIBUTION" && (
                  <>
                    <label className="block space-y-0.5">
                      <span className="block text-[11px] text-[var(--cv-ink-muted)]">
                        Employee amount (₹)
                      </span>
                      <input
                        type="text"
                        inputMode="decimal"
                        placeholder="Optional"
                        value={editDraft.employee_amount}
                        onChange={(e) =>
                          setEditDraft({ ...editDraft, employee_amount: e.target.value })
                        }
                        className="w-full px-2 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[12px]"
                      />
                    </label>
                    <label className="block space-y-0.5">
                      <span className="block text-[11px] text-[var(--cv-ink-muted)]">
                        Employer amount (₹)
                      </span>
                      <input
                        type="text"
                        inputMode="decimal"
                        placeholder="Optional"
                        value={editDraft.employer_amount}
                        onChange={(e) =>
                          setEditDraft({ ...editDraft, employer_amount: e.target.value })
                        }
                        className="w-full px-2 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[12px]"
                      />
                    </label>
                    <p className="col-span-2 text-[11px] text-[var(--cv-ink-muted)]">
                      Employee + employer must add up to the total amount. Leave both empty if
                      unknown; the interest split will be marked estimated.
                    </p>
                  </>
                )}
                {editingEv.instrument_kind === "epf" && editDraft.event_type === "OPENING_LOT" && (
                  <>
                    <label className="block space-y-0.5 col-span-2 md:col-span-3">
                      <span className="block text-[11px] text-[var(--cv-ink-muted)]">
                        Part of this balance in the taxable account (₹)
                      </span>
                      <input
                        type="text"
                        inputMode="decimal"
                        placeholder="Optional; leave blank if unknown"
                        value={editDraft.taxable_corpus}
                        onChange={(e) =>
                          setEditDraft({ ...editDraft, taxable_corpus: e.target.value })
                        }
                        className="w-full px-2 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[12px]"
                      />
                    </label>
                    <p className="col-span-2 text-[11px] text-[var(--cv-ink-muted)]">
                      {beforeEpfTaxableStart(editDraft.trade_date)
                        ? "An opening balance before 1 April 2021 is all non-taxable."
                        : "Optional. The part of this opening balance already in the taxable account; leave blank if you don't know, and interest on it will be shown as unknown."}
                    </p>
                  </>
                )}
              </div>
              {editHint && (
                <p className="text-[11px] text-[var(--cv-ink-muted)]" aria-live="polite">
                  {editHint}
                </p>
              )}
              {editShortfall && editShortfall.eventId === editingEv.id && (
                <ShortfallNotice
                  shortfalls={editShortfall.shortfalls}
                  message={editShortfall.message}
                  busy={actionBusy}
                  confirmLabel="Record anyway"
                  onConfirm={async () => {
                    setActionBusy(true);
                    setActionErr(null);
                    try {
                      const original = eventFormValues(editingEv);
                      const payload = {
                        ...changedEventFields(original, editDraft),
                        confirm_shortfall: true,
                      };
                      await onEditEvent(editShortfall.eventId, payload);
                      setActionMsg(
                        eventEditSavedMessage(
                          original,
                          editDraft,
                          editShortfall.eventId,
                          editingEv.instrument_name
                        )
                      );
                      setEditShortfall(null);
                      setEditingEv(null);
                    } catch (err) {
                      setActionErr(
                        err instanceof Error ? err.message : "Failed to update transaction"
                      );
                    } finally {
                      setActionBusy(false);
                    }
                  }}
                  onCancel={() => setEditShortfall(null)}
                />
              )}
              <div className="flex items-center gap-2">
                <button
                  type="submit"
                  disabled={actionBusy}
                  className="px-3 py-1.5 rounded-[6px] bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] text-[12px] font-semibold disabled:opacity-50"
                >
                  {actionBusy ? "Saving…" : "Save changes"}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setEditingEv(null);
                    setActionErr(null);
                    setEditShortfall(null);
                  }}
                  className="px-3 py-1.5 rounded-[6px] border border-[var(--cv-rule)] text-[12px]"
                >
                  Cancel
                </button>
              </div>
            </form>
          )}

          <LedgerTable
            data={filteredEvents}
            columns={eventColumns}
            getRowId={(r) => r.id}
            numericColumnIds={["quantity", "price", "amount"]}
            onRowClick={(e) => onSelectInstrument(e.instrument_id)}
            renderToolbar={(filtered) => (
              <div className="flex flex-wrap items-center gap-2 text-[12px]">
                <div className="inline-flex items-center border border-[var(--cv-rule)] rounded-[6px] bg-[var(--cv-surface-raised)] p-0.5">
                  {(
                    [
                      ["all", "All"],
                      ["buys", "Buys"],
                      ["sells", "Sells"],
                      ["income", "Div & Int"],
                      ["other", "PF / Other"],
                    ] as const
                  ).map(([id, lbl]) => (
                    <button
                      key={id}
                      type="button"
                      onClick={() => setEvFilter(id)}
                      className={`px-2 py-0.5 rounded-[4px] ${
                        evFilter === id
                          ? "bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold"
                          : "text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
                      }`}
                    >
                      {lbl}
                    </button>
                  ))}
                </div>

                {filtered.length > 0 && (
                  <button
                    type="button"
                    onClick={() => {
                      setConfirmBulkDelete(false);
                      setSelectedEventIds(new Set(filtered.map((r) => r.id)));
                    }}
                    className="px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)] hover:border-[var(--cv-accent)]"
                  >
                    Select visible ({filtered.length})
                  </button>
                )}
                {selectedEventIds.size > 0 && (
                  <>
                    <button
                      type="button"
                      onClick={() => {
                        setConfirmBulkDelete(false);
                        setSelectedEventIds(new Set());
                      }}
                      className="px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]"
                    >
                      Clear
                    </button>
                    {!confirmBulkDelete ? (
                      <button
                        type="button"
                        onClick={() => setConfirmBulkDelete(true)}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-[5px] border border-[var(--cv-loss)] bg-[var(--cv-loss-soft)] text-[var(--cv-loss)] font-semibold"
                      >
                        <Trash2 className="w-3 h-3" />
                        <span>Delete selected ({selectedEventIds.size})</span>
                      </button>
                    ) : (
                      <span className="inline-flex items-center gap-1">
                        <button
                          type="button"
                          disabled={actionBusy}
                          onClick={async () => {
                            setActionBusy(true);
                            setActionErr(null);
                            setDeleteShortfall(null);
                            try {
                              const ids = Array.from(selectedEventIds);
                              await onBulkDeleteEvents(ids);
                              setSelectedEventIds(new Set());
                              setConfirmBulkDelete(false);
                              setActionMsg(`Deleted ${ids.length} selected transaction(s).`);
                            } catch (err) {
                              if (
                                err instanceof ApiError &&
                                err.status === 409 &&
                                err.shortfalls.length > 0
                              ) {
                                setConfirmBulkDelete(false);
                                setDeleteShortfall({
                                  shortfalls: err.shortfalls,
                                  message: err.message,
                                  eventIds: Array.from(selectedEventIds),
                                });
                              } else {
                                setActionErr(
                                  err instanceof Error
                                    ? err.message
                                    : "Failed to delete selected transactions"
                                );
                              }
                            } finally {
                              setActionBusy(false);
                            }
                          }}
                          className="px-2.5 py-1 rounded-[5px] bg-[var(--cv-loss)] text-white font-semibold disabled:opacity-50"
                        >
                          {actionBusy ? "Deleting…" : `Confirm delete (${selectedEventIds.size})`}
                        </button>
                        <button
                          type="button"
                          onClick={() => setConfirmBulkDelete(false)}
                          className="px-2 py-1 rounded-[5px] border border-[var(--cv-rule)]"
                        >
                          Cancel
                        </button>
                      </span>
                    )}
                  </>
                )}
              </div>
            )}
          />
        </div>
      )}
    </div>
  );
};
