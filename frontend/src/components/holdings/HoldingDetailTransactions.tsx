import { Copy, Pencil, Trash2 } from "../ui/icons";
import React from "react";
import type { components } from "../../api/schema";
import { ApiError, type Shortfall } from "../../lib/api";
import { eventFormValues, type EventEditPayload, type EventFormValues } from "../../lib/eventEdit";
import {
  eventEditDisabledReason,
  hidesEventUnitsAndPrice,
  isFdSnapshot,
  needsCostOrDate,
  showsEventAmount,
} from "../../lib/holdingsPanel";
import { EnterRateButton } from "../common/EnterRateButton";
import { QualityBadge } from "../common/QualityBadge";
import { ShortfallNotice } from "../common/ShortfallNotice";
import { Money } from "../money/Money";
import { accountNameWithOwner } from "../../lib/pan";
import { HoldingEventEditForm } from "./HoldingEventEditForm";
import { Button, Callout, IconButton } from "../ui";
import { formatUnits } from "../../lib/units";
import { eventTypeLabel } from "../../lib/labels";

type HoldingDetailResponse = components["schemas"]["HoldingDetailResponse"];
type RecentEventDto = components["schemas"]["RecentEventDto"];

export const HoldingDetailTransactions: React.FC<{
  detail: HoldingDetailResponse;
  privacy: boolean;
  mutBusy: boolean;
  setMutBusy: React.Dispatch<React.SetStateAction<boolean>>;
  mutErr: string | null;
  setMutErr: React.Dispatch<React.SetStateAction<string | null>>;
  editingEvId: number | null;
  setEditingEvId: React.Dispatch<React.SetStateAction<number | null>>;
  evDraft: EventFormValues;
  setEvDraft: React.Dispatch<React.SetStateAction<EventFormValues>>;
  editShortfall: {
    shortfalls: Shortfall[];
    message: string;
    eventId: number;
  } | null;
  setEditShortfall: React.Dispatch<React.SetStateAction<{
    shortfalls: Shortfall[];
    message: string;
    eventId: number;
  } | null>>;
  deleteShortfall: {
    shortfalls: Shortfall[];
    message: string;
    eventId: number;
  } | null;
  setDeleteShortfall: React.Dispatch<React.SetStateAction<{
    shortfalls: Shortfall[];
    message: string;
    eventId: number;
  } | null>>;
  confirmDeleteEvId: number | null;
  setConfirmDeleteEvId: React.Dispatch<React.SetStateAction<number | null>>;
  setCostEntryEvId: React.Dispatch<React.SetStateAction<number | null>>;
  onEditEvent: (eventId: number, payload: EventEditPayload) => Promise<void>;
  onDeleteEvent: (eventId: number, confirmShortfall?: boolean) => Promise<void>;
  /** Why this row can't be duplicated, or undefined when it can. */
  duplicateReason: (ev: RecentEventDto) => string | undefined;
  onDuplicateEvent: (ev: RecentEventDto) => void;
}> = ({
  detail,
  privacy,
  mutBusy,
  setMutBusy,
  mutErr,
  setMutErr,
  editingEvId,
  setEditingEvId,
  evDraft,
  setEvDraft,
  editShortfall,
  setEditShortfall,
  deleteShortfall,
  setDeleteShortfall,
  confirmDeleteEvId,
  setConfirmDeleteEvId,
  setCostEntryEvId,
  onEditEvent,
  onDeleteEvent,
  duplicateReason,
  onDuplicateEvent,
}) => (
          <div className="space-y-1.5">
            <h3 className="font-semibold text-base">
              {detail.fixed_deposits?.some((deposit) => deposit.tracking === "summary")
                ? "Balance snapshots" : "Transactions"} ({detail.events.length})
            </h3>
            {mutErr && (
              <Callout tone="error">{mutErr}</Callout>
            )}
            {deleteShortfall && (
              <ShortfallNotice
                shortfalls={deleteShortfall.shortfalls}
                message={deleteShortfall.message}
                busy={mutBusy}
                confirmLabel="Delete anyway"
                onConfirm={async () => {
                  setMutBusy(true);
                  setMutErr(null);
                  try {
                    await onDeleteEvent(deleteShortfall.eventId, true);
                    setDeleteShortfall(null);
                    setConfirmDeleteEvId(null);
                  } catch (err) {
                    setMutErr(
                      err instanceof Error ? err.message : "Failed to delete event"
                    );
                  } finally {
                    setMutBusy(false);
                  }
                }}
                onCancel={() => setDeleteShortfall(null)}
              />
            )}

            <HoldingEventEditForm
              key={editingEvId}
              detail={detail}
              editingEvId={editingEvId}
              evDraft={evDraft}
              setEvDraft={setEvDraft}
              mutBusy={mutBusy}
              setMutBusy={setMutBusy}
              setMutErr={setMutErr}
              editShortfall={editShortfall}
              setEditShortfall={setEditShortfall}
              onEditEvent={onEditEvent}
              setEditingEvId={setEditingEvId}
            />


            <div className="border border-rule rounded-box overflow-auto max-h-[300px]" tabIndex={0}>
              <table className="cv-ledger-table cv-ledger-table-compact cv-transactions-table w-full text-xs sm:text-sm">
                <thead>
                  <tr>
                    <th>Date</th>
                    <th>Type</th>
                    <th className="num">Qty</th>
                    <th className="num">Amount</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {detail.events.map((ev) => (
                    <React.Fragment key={ev.id}>
                      <tr>
                        <td className="font-mono-figure text-xs whitespace-nowrap sm:text-xs">
                          {ev.trade_date}
                        </td>
                        <td className="text-xs sm:text-xs">
                          <span className="break-words">
                            {isFdSnapshot(ev) ? "Bank balance" : eventTypeLabel(ev.event_type)}
                          </span>
                          {ev.linked_vest_key && (
                            <span className="ml-1 inline-block rounded px-1 py-0.5 text-2xs font-medium bg-surface-sunken text-ink-muted border border-rule">
                              Cover sale
                            </span>
                          )}
                          {ev.event_type === "RSU_VEST" &&
                            ev.withheld_shares &&
                            Number(ev.withheld_shares) > 0 && (
                              <span className="ml-1 text-2xs text-ink-muted">
                                ({ev.withheld_shares} withheld)
                              </span>
                            )}
                          <span className="block text-2xs text-ink-muted [overflow-wrap:anywhere]">
                            {accountNameWithOwner(ev.account_label, ev.owner_pan)}
                          </span>
                        </td>
                        <td className="num whitespace-nowrap">
                          <span className="inline-flex flex-col items-end">
                            <span>
                              {hidesEventUnitsAndPrice({
                                instrument_kind: detail.holding.kind,
                                event_type: ev.event_type,
                              })
                                ? "—"
                                : formatUnits(ev.quantity, 3)}
                            </span>
                            {ev.statement_note && (
                              <span className="text-2xs text-ink-muted text-right max-w-[180px] whitespace-normal leading-tight">
                                {ev.statement_note}
                              </span>
                            )}
                          </span>
                        </td>
                        <td className="num">
                          <span
                            className={`inline-flex flex-col items-end gap-0.5 ${
                              // Room for the badge's longest word beside the rate link.
                              ev.quality_reasons?.includes("fx_rate_missing") ? "min-w-20" : ""
                            }`}
                          >
                            {showsEventAmount(ev) ? (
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
                              quality={ev.quality}
                              subject={`${eventTypeLabel(ev.event_type)} on ${ev.trade_date}`}
                              compact
                            />
                          </span>
                        </td>
                        <td>
                          <span className="inline-flex flex-wrap items-center gap-0.5 sm:gap-1.5">
                            {needsCostOrDate(ev) && !ev.nps_scheme_change && (
                              <Button
                                variant="link"
                                size="sm"
                                onClick={() => {
                                  setMutErr(null);
                                  setEditingEvId(null);
                                  setConfirmDeleteEvId(null);
                                  setCostEntryEvId(ev.id);
                                }}
                              >
                                Enter cost
                              </Button>
                            )}
                            {ev.quality_reasons?.includes("fx_rate_missing") && (
                              <EnterRateButton quality={ev.quality} />
                            )}
                            <IconButton
                              size="sm"
                              label={`Edit transaction ${ev.id}`}
                              title={eventEditDisabledReason(ev) ?? "Edit transaction"}
                              disabled={Boolean(eventEditDisabledReason(ev))}
                              onClick={() => {
                                if (eventEditDisabledReason(ev)) return;
                                setMutErr(null);
                                setEditShortfall(null);
                                setConfirmDeleteEvId(null);
                                setCostEntryEvId(null);
                                setEditingEvId(ev.id);
                                setEvDraft(eventFormValues(ev));
                              }}
                            >
                              <Pencil />
                            </IconButton>
                            <IconButton
                              size="sm"
                              label={`Duplicate transaction ${ev.id}`}
                              title={duplicateReason(ev) ?? "Duplicate transaction"}
                              disabled={Boolean(duplicateReason(ev))}
                              onClick={() => onDuplicateEvent(ev)}
                            >
                              <Copy />
                            </IconButton>
                            <IconButton
                              size="sm"
                              label={`Delete transaction ${ev.id}`}
                              title="Delete transaction"
                              onClick={() => {
                                setEditingEvId(null);
                                setConfirmDeleteEvId(ev.id);
                              }}
                              variant="ghost-danger"
                            >
                              <Trash2 />
                            </IconButton>
                          </span>
                        </td>
                      </tr>
                      {confirmDeleteEvId === ev.id && (
                        <tr>
                          <td colSpan={5} className="bg-surface-sunken">
                            <div className="flex flex-wrap items-center gap-2 py-1 text-xs">
                              <span className="font-semibold text-ink">
                                {ev.nps_scheme_change
                                  ? "Delete the whole NPS scheme change (all its rows)?"
                                  : ev.event_type === "RSU_VEST" &&
                                    ev.rsu_vest_key &&
                                    !detail.events.some(
                                      (other) =>
                                        other.id !== ev.id &&
                                        other.event_type === "RSU_VEST" &&
                                        (other.owner_pan ?? "") === (ev.owner_pan ?? "") &&
                                        other.rsu_vest_key === ev.rsu_vest_key
                                    ) &&
                                    detail.events.some(
                                      (other) =>
                                        other.event_type === "SELL" &&
                                        (other.owner_pan ?? "") === (ev.owner_pan ?? "") &&
                                        other.linked_vest_key === ev.rsu_vest_key
                                    )
                                  ? "Delete this RSU vest and its linked cover sales?"
                                  : "Delete this transaction?"}
                              </span>
                              <Button
                                variant="danger"
                                size="sm"
                                disabled={mutBusy}
                                onClick={async () => {
                                  setMutBusy(true);
                                  setMutErr(null);
                                  setDeleteShortfall(null);
                                  try {
                                    await onDeleteEvent(ev.id);
                                    setConfirmDeleteEvId(null);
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
                                      setMutErr(
                                        err instanceof Error ? err.message : "Failed to delete event"
                                      );
                                    }
                                  } finally {
                                    setMutBusy(false);
                                  }
                                }}
                              >
                                Delete
                              </Button>
                              <Button size="sm" onClick={() => setConfirmDeleteEvId(null)}>
                                Cancel
                              </Button>
                            </div>
                          </td>
                        </tr>
                      )}
                    </React.Fragment>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
  );
