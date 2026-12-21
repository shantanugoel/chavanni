import { useEffect, useMemo, useState } from "react";
import type { ColumnDef } from "@tanstack/react-table";
import type { components } from "../api/schema";
import type { Shortfall } from "../lib/api";
import { eventFormValues, eventEditHint, type EventFormValues } from "../lib/eventEdit";
import { eventTypeTone } from "../lib/overview";
import { showsEventAmount } from "../lib/holdingsPanel";
import { QualityBadge } from "../components/common/QualityBadge";
import { Money } from "../components/money/Money";
import { accountNameWithOwner } from "../lib/pan";
import { Badge } from "../components/ui/Badge";
import { IconButton } from "../components/ui/IconButton";
import { EditIcon, TrashIcon } from "../components/ui/icons";

type RecentEventDto = components["schemas"]["RecentEventDto"];

type EvFilter = "all" | "buys" | "sells" | "income" | "other";

export function useHoldingsEvents({
  events,
  subTab,
  privacy,
  onDeleteEvent,
}: {
  events: RecentEventDto[];
  subTab: "positions" | "lots" | "events";
  privacy: boolean;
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

  const selectedHasSchemeChange = useMemo(
    () => events.some((e) => selectedEventIds.has(e.id) && e.nps_scheme_change),
    [events, selectedEventIds]
  );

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
          <span className="font-mono text-xs whitespace-nowrap">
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
              <Badge className="whitespace-nowrap">
                Already counted
              </Badge>
            );
          }
          return (
            <span className="inline-flex flex-wrap items-center gap-1">
              <Badge
                tone={eventTypeTone(ev.event_type)} className="whitespace-nowrap"
              >
                {ev.event_type}
              </Badge>
              {ev.nps_scheme_change && (
                <Badge
                  title={`Part of NPS scheme change${ev.nps_change_id ? ` ${ev.nps_change_id}` : ""}`}
                   className="whitespace-nowrap"
                >
                  NPS scheme change
                </Badge>
              )}
            </span>
          );
        },
      },
      {
        accessorKey: "instrument_name",
        header: "Instrument",
        cell: ({ row }) => (
          <span
            className="line-clamp-2 min-w-[12rem] max-w-[18rem] font-medium"
            title={row.original.instrument_name}
          >
            {row.original.instrument_name}
          </span>
        ),
      },
      {
        accessorKey: "account_label",
        header: "Account",
        cell: ({ row }) => (
          <span
            className="line-clamp-2 min-w-[10rem] max-w-[16rem]"
            title={accountNameWithOwner(row.original.account_label, row.original.owner_pan)}
          >
            {accountNameWithOwner(row.original.account_label, row.original.owner_pan)}
          </span>
        ),
      },
      {
        id: "quantity",
        accessorFn: (r) => Number(r.quantity),
        header: "Units",
        cell: ({ row }) => (
          <span className="inline-flex flex-col items-end">
            <span>{Number(row.original.quantity).toFixed(4)}</span>
            {row.original.statement_note && (
              <span className="text-xs text-ink-muted text-right max-w-[180px] whitespace-normal leading-snug">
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
              <span className="text-ink-muted">—</span>
            ) : partlyAdded || showsEventAmount(ev) ? (
              <Money value={ev.amount} privacy={privacy} decimals={2} />
            ) : (
              <span className="text-ink-muted">—</span>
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
          return (
            <span
              className="inline-flex items-center gap-1.5"
              onClick={(e) => e.stopPropagation()}
            >
              <IconButton
                aria-label={`Edit event ${ev.id}`}
                title={
                  ev.nps_scheme_change
                    ? "Scheme change rows can't be edited; delete the change and enter it again"
                    : "Edit transaction"
                }
                disabled={ev.nps_scheme_change}
                onClick={() => {
                  if (ev.nps_scheme_change) return;
                  setConfirmDeleteEvId(null);
                  setActionErr(null);
                  setActionMsg(null);
                  setEditShortfall(null);
                  setDeleteShortfall(null);
                  setEditingEv(ev);
                  setEditDraft(eventFormValues(ev));
                }}
                appearance="outline"
              >
                <EditIcon className="w-3 h-3" />
              </IconButton>
              <IconButton
                aria-label={`Delete event ${ev.id}`}
                title="Delete transaction"
                onClick={() => {
                  setEditingEv(null);
                  setActionErr(null);
                  setActionMsg(null);
                  setConfirmDeleteEvId(ev.id);
                }}
                tone="danger"
                appearance="outline"
              >
                <TrashIcon className="w-3 h-3" />
              </IconButton>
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
    filteredEvents,
    eventColumns,
    editHint,
    selectedHasSchemeChange,
    onDeleteEvent,
  };
}

export type HoldingsEventsState = ReturnType<typeof useHoldingsEvents>;
