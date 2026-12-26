import { Pencil, Trash2 } from "../components/ui/icons";
import { useEffect, useMemo, useState } from "react";
import type { ColumnDef } from "@tanstack/react-table";
import type { components } from "../api/schema";
import type { Shortfall } from "../lib/api";
import { eventFormValues, eventEditHint, type EventFormValues } from "../lib/eventEdit";
import { eventTypePillClass } from "../lib/overview";
import {
  eventEditDisabledReason,
  hidesEventUnitsAndPrice,
  showsEventAmount,
} from "../lib/holdingsPanel";
import { QualityBadge } from "../components/common/QualityBadge";
import { Money } from "../components/money/Money";
import { accountNameWithOwner } from "../lib/pan";
import { formatUnits } from "../lib/units";
import { eventTypeLabel } from "../lib/labels";

type RecentEventDto = components["schemas"]["RecentEventDto"];

/** A statement balance that adds nothing, because its units were already in the ledger. */
function alreadyCounted(ev: RecentEventDto): boolean {
  return ev.event_type === "OPENING_LOT" && ev.statement_units != null && Number(ev.quantity) === 0;
}

type EvFilter = "all" | "buys" | "sells" | "income" | "other";

const BUY_EVENT_TYPES = new Set(["BUY", "SWITCH_IN", "OPENING_LOT", "SGB_ISSUE", "RSU_VEST"]);
const SELL_EVENT_TYPES = new Set(["SELL", "SWITCH_OUT", "REDEMPTION"]);
const INCOME_EVENT_TYPES = new Set(["DIVIDEND", "DIVIDEND_REINVEST", "INTEREST"]);

export function useHoldingsEvents({
  events,
  subTab,
  privacy,
  scopeKey,
  onDeleteEvent,
}: {
  events: RecentEventDto[];
  subTab: "positions" | "lots" | "events";
  privacy: boolean;
  scopeKey: string;
  onDeleteEvent: (eventId: number, confirmShortfall?: boolean) => Promise<void>;
}) {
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
    foreign_tax_withheld: "",
    dividend_tax_date: "",
    dividend_tax_country: "",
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

  // A different PAN/bucket has different events: clear selections, drafts and confirmations so
  // an action can never be applied to rows from the previous scope.
  useEffect(() => {
    setSelectedEventIds(new Set());
    setEditingEv(null);
    setEditShortfall(null);
    setDeleteShortfall(null);
    setActionErr(null);
    setActionMsg(null);
    setConfirmDeleteEvId(null);
    setConfirmBulkDelete(false);
  }, [scopeKey]);

  const selectedHasSchemeChange = useMemo(
    () => events.some((e) => selectedEventIds.has(e.id) && e.nps_scheme_change),
    [events, selectedEventIds]
  );

  const selectedLinkedCoverCount = useMemo(() => {
    const coverIds = new Set<number>();
    for (const e of events) {
      if (!selectedEventIds.has(e.id) || e.event_type !== "RSU_VEST" || !e.rsu_vest_key) continue;
      const key = e.rsu_vest_key;
      const pan = e.owner_pan ?? "";
      const hasSurvivingVest = events.some(
        (other) =>
          !selectedEventIds.has(other.id) &&
          other.event_type === "RSU_VEST" &&
          other.instrument_id === e.instrument_id &&
          (other.owner_pan ?? "") === pan &&
          other.rsu_vest_key === key
      );
      if (hasSurvivingVest) continue;
      for (const other of events) {
        if (
          !selectedEventIds.has(other.id) &&
          other.event_type === "SELL" &&
          other.instrument_id === e.instrument_id &&
          (other.owner_pan ?? "") === pan &&
          other.linked_vest_key === key
        ) {
          coverIds.add(other.id);
        }
      }
    }
    return coverIds.size;
  }, [events, selectedEventIds]);

  const filteredEvents = useMemo(() => {
    if (evFilter === "all") return events;
    return events.filter((e) => {
      const t = e.event_type.toUpperCase();
      if (evFilter === "buys") return BUY_EVENT_TYPES.has(t);
      if (evFilter === "sells") return SELL_EVENT_TYPES.has(t);
      if (evFilter === "income") return INCOME_EVENT_TYPES.has(t);
      return !BUY_EVENT_TYPES.has(t) && !SELL_EVENT_TYPES.has(t) && !INCOME_EVENT_TYPES.has(t);
    });
  }, [events, evFilter]);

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
          <span className="font-mono-code text-sm whitespace-nowrap">
            {row.original.trade_date}
          </span>
        ),
      },
      {
        id: "event_type",
        // The filter finds the words on screen and the code in an export.
        accessorFn: (r) => `${alreadyCounted(r) ? "Already counted" : eventTypeLabel(r.event_type)} ${r.event_type}`,
        header: "Event",
        cell: ({ row }) => {
          const ev = row.original;
          if (alreadyCounted(ev)) {
            return (
              <span className="px-1.5 py-0.5 text-2xs font-semibold rounded-badge border whitespace-nowrap border-rule-strong bg-surface-sunken text-ink-muted">
                Already counted
              </span>
            );
          }
          return (
            <span className="inline-flex flex-wrap items-center gap-1">
              <span
                className={`px-1.5 py-0.5 text-2xs font-semibold rounded-badge border whitespace-nowrap ${eventTypePillClass(
                  ev.event_type
                )}`}
              >
                {eventTypeLabel(ev.event_type)}
              </span>
              {ev.nps_scheme_change && (
                <span
                  title={`Part of NPS scheme change${ev.nps_change_id ? ` ${ev.nps_change_id}` : ""}`}
                  className="px-1.5 py-0.5 text-2xs font-semibold rounded-badge border whitespace-nowrap border-rule-strong bg-surface-sunken text-ink-muted"
                >
                  NPS scheme change
                </span>
              )}
              {ev.linked_vest_key && (
                <span
                  title="Sold to cover tax for linked RSU vest"
                  className="px-1.5 py-0.5 text-2xs font-semibold rounded-badge border whitespace-nowrap border-rule-strong bg-surface-sunken text-ink-muted"
                >
                  Cover sale
                </span>
              )}
              {ev.event_type === "RSU_VEST" && ev.withheld_shares && (
                <span
                  title={`${ev.withheld_shares} shares withheld for tax`}
                  className="px-1.5 py-0.5 text-2xs font-semibold rounded-badge border whitespace-nowrap border-rule-strong bg-surface-sunken text-ink-muted"
                >
                  {ev.withheld_shares} withheld
                </span>
              )}
            </span>
          );
        },
      },
      {
        accessorKey: "instrument_name",
        header: "Instrument",
        cell: ({ row }) => <span className="font-semibold">{row.original.instrument_name}</span>,
      },
      {
        accessorKey: "account_label",
        header: "Account",
        cell: ({ row }) => (
          <span>{accountNameWithOwner(row.original.account_label, row.original.owner_pan)}</span>
        ),
      },
      {
        id: "quantity",
        accessorFn: (r) => Number(r.quantity),
        header: "Units",
        cell: ({ row }) => hidesEventUnitsAndPrice(row.original) ? "—" : (
          <span className="inline-flex flex-col items-end">
            <span>{formatUnits(row.original.quantity, 4)}</span>
            {row.original.statement_note && (
              <span className="text-2xs text-ink-muted text-right max-w-[180px] whitespace-normal leading-tight">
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
        cell: ({ row }) => hidesEventUnitsAndPrice(row.original) ? "—" : (
          <Money
            value={row.original.price}
            privacy={privacy}
            decimals={2}
            currency={row.original.currency}
          />
        ),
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
              <span className="text-ink-muted">—</span>
            ) : partlyAdded || showsEventAmount(ev) ? (
              <Money
                value={ev.amount}
                privacy={privacy}
                decimals={2}
                currency={ev.currency}
              />
            ) : (
              <span className="text-ink-muted">—</span>
            )}
            <QualityBadge
              quality={row.original.quality}
              subject={`${eventTypeLabel(ev.event_type)} ${ev.instrument_name} on ${ev.trade_date}`}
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
          const editDisabledReason = eventEditDisabledReason(ev);
          return (
            <span
              className="inline-flex items-center gap-1.5"
              onClick={(e) => e.stopPropagation()}
            >
              <button
                type="button"
                aria-label={`Edit event ${ev.id}`}
                title={editDisabledReason ?? "Edit transaction"}
                disabled={Boolean(editDisabledReason)}
                onClick={() => {
                  if (editDisabledReason) return;
                  setConfirmDeleteEvId(null);
                  setActionErr(null);
                  setActionMsg(null);
                  setEditShortfall(null);
                  setDeleteShortfall(null);
                  setEditingEv(ev);
                  setEditDraft(eventFormValues(ev));
                }}
                className="p-1 rounded-item border border-rule text-ink-muted hover:text-accent hover:border-accent disabled:opacity-40 disabled:cursor-not-allowed"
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
                className="p-1 rounded-item border border-rule text-ink-muted hover:text-loss hover:border-loss"
              >
                <Trash2 className="w-3 h-3" />
              </button>
            </span>
          );
        },
      },
    ],
    [privacy, selectedEventIds]
  );

  const editHint = editingEv
    ? eventEditHint(
        eventFormValues(editingEv),
        editDraft,
        editingEv.instrument_kind,
        editingEv.currency || "INR"
      )
    : null;

  return {
    evFilter,
    setEvFilter,
    selectedEventIds,
    setSelectedEventIds,
    editingEv,
    setEditingEv,
    editDraft,
    setEditDraft,
    confirmDeleteEvId,
    setConfirmDeleteEvId,
    confirmBulkDelete,
    setConfirmBulkDelete,
    actionBusy,
    setActionBusy,
    actionErr,
    setActionErr,
    actionMsg,
    setActionMsg,
    editShortfall,
    setEditShortfall,
    deleteShortfall,
    setDeleteShortfall,
    allEvents: events,
    filteredEvents,
    eventColumns,
    editHint,
    selectedHasSchemeChange,
    selectedLinkedCoverCount,
    onDeleteEvent,
  };
}

export type HoldingsEventsState = ReturnType<typeof useHoldingsEvents>;
