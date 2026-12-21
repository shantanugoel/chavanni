import React from "react";
import type { components } from "../../api/schema";
import { ApiError, type Shortfall } from "../../lib/api";
import { eventFormValues, type EventEditPayload, type EventFormValues } from "../../lib/eventEdit";
import { needsCostOrDate, showsEventAmount } from "../../lib/holdingsPanel";
import { QualityBadge } from "../common/QualityBadge";
import { ShortfallNotice } from "../common/ShortfallNotice";
import { Money } from "../money/Money";
import { accountNameWithOwner } from "../../lib/pan";
import { HoldingEventEditForm } from "./HoldingEventEditForm";
import { Button } from "../ui/Button";
import { IconButton } from "../ui/IconButton";
import { EditIcon, TrashIcon } from "../ui/icons";
import { ScrollArea } from "../ui/ScrollArea";

type HoldingDetailResponse = components["schemas"]["HoldingDetailResponse"];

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
}) => (
          <div className="space-y-1.5">
            <h4 className="font-medium text-sm">Transactions ({detail.events.length})</h4>
            {mutErr && (
              <div
                role="alert"
                className="p-2 rounded-sm border border-error bg-error-soft text-error text-xs"
              >
                {mutErr}
              </div>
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


            <ScrollArea label="Transactions of this holding" className="max-h-[300px]">
              <table className="cv-ledger-table cv-ledger-table-compact cv-transactions-table w-full text-2xs sm:text-xs">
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
                        <td className="font-mono text-2xs whitespace-nowrap sm:text-2xs">
                          {ev.trade_date}
                        </td>
                        <td className="text-2xs sm:text-2xs">
                          <span className="break-words">{ev.event_type}</span>
                          <span className="block text-2xs text-ink-muted [overflow-wrap:anywhere]">
                            {accountNameWithOwner(ev.account_label, ev.owner_pan)}
                          </span>
                        </td>
                        <td className="num whitespace-nowrap">
                          <span className="inline-flex flex-col items-end">
                            <span>
                              {Number.isFinite(Number(ev.quantity))
                                ? Number(ev.quantity).toFixed(3)
                                : ev.quantity}
                            </span>
                            {ev.statement_note && (
                              <span className="text-xs text-ink-muted text-right max-w-[180px] whitespace-normal leading-snug">
                                {ev.statement_note}
                              </span>
                            )}
                          </span>
                        </td>
                        <td className="num">
                          <span className="inline-flex flex-col items-end gap-0.5">
                            {showsEventAmount(ev) ? (
                              <Money value={ev.amount} privacy={privacy} decimals={2} />
                            ) : (
                              <span className="text-ink-muted">—</span>
                            )}
                            <QualityBadge
                              quality={ev.quality}
                              subject={`${ev.event_type} on ${ev.trade_date}`}
                              compact
                            />
                          </span>
                        </td>
                        <td>
                          <span className="inline-flex flex-wrap items-center gap-0.5 sm:gap-1.5">
                            {needsCostOrDate(ev) && !ev.nps_scheme_change && (
                              <Button
                                onClick={() => {
                                  setMutErr(null);
                                  setEditingEvId(null);
                                  setConfirmDeleteEvId(null);
                                  setCostEntryEvId(ev.id);
                                }}
                                variant="link"
                                size="xs"
                              >
                                Enter cost
                              </Button>
                            )}
                            <IconButton
                              aria-label={`Edit transaction ${ev.id}`}
                              title={
                                ev.nps_scheme_change
                                  ? "Scheme change rows can't be edited; delete the change and enter it again"
                                  : "Edit transaction"
                              }
                              disabled={ev.nps_scheme_change}
                              onClick={() => {
                                if (ev.nps_scheme_change) return;
                                setMutErr(null);
                                setEditShortfall(null);
                                setConfirmDeleteEvId(null);
                                setCostEntryEvId(null);
                                setEditingEvId(ev.id);
                                setEvDraft(eventFormValues(ev));
                              }}
                            >
                              <EditIcon className="w-3.5 h-3.5" />
                            </IconButton>
                            <IconButton
                              aria-label={`Delete transaction ${ev.id}`}
                              title="Delete transaction"
                              onClick={() => {
                                setEditingEvId(null);
                                setConfirmDeleteEvId(ev.id);
                              }}
                              tone="danger"
                            >
                              <TrashIcon className="w-3.5 h-3.5" />
                            </IconButton>
                          </span>
                        </td>
                      </tr>
                      {confirmDeleteEvId === ev.id && (
                        <tr>
                          <td colSpan={5} className="bg-surface-sunken">
                            <div className="flex flex-wrap items-center gap-2 py-1 text-2xs">
                              <span className="font-medium text-ink">
                                {ev.nps_scheme_change
                                  ? "Delete the whole NPS scheme change (all its rows)?"
                                  : "Delete this transaction?"}
                              </span>
                              <Button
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
                                variant="danger"
                                size="xs"
                              >
                                Delete
                              </Button>
                              <Button
                                onClick={() => setConfirmDeleteEvId(null)}
                                variant="secondary"
                                size="xs"
                              >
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
            </ScrollArea>
          </div>
  );
