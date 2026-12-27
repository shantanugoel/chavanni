import React, { useEffect, useState } from "react";
import type { components } from "../../api/schema";
import { ApiError, type Shortfall } from "../../lib/api";
import {
  editEventChanges,
  eventEditHint,
  eventFormValues,
  type EventEditPayload,
  type EventFormValues,
} from "../../lib/eventEdit";
import { ShortfallNotice } from "../common/ShortfallNotice";
import { makeSaveKey } from "../../lib/saveKey";
import { Button } from "../ui";
import { EventEditFields } from "./EventEditFields";


type HoldingDetailResponse = components["schemas"]["HoldingDetailResponse"];

export const HoldingEventEditForm: React.FC<{
  detail: HoldingDetailResponse;
  editingEvId: number | null;
  evDraft: EventFormValues;
  setEvDraft: React.Dispatch<React.SetStateAction<EventFormValues>>;
  mutBusy: boolean;
  setMutBusy: React.Dispatch<React.SetStateAction<boolean>>;
  setMutErr: React.Dispatch<React.SetStateAction<string | null>>;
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
  onEditEvent: (eventId: number, payload: EventEditPayload) => Promise<void>;
  setEditingEvId: React.Dispatch<React.SetStateAction<number | null>>;
}> = ({
  detail,
  editingEvId,
  evDraft,
  setEvDraft,
  mutBusy,
  setMutBusy,
  setMutErr,
  editShortfall,
  setEditShortfall,
  onEditEvent,
  setEditingEvId,
}) => {
  const [saveKey, setSaveKey] = useState(() => makeSaveKey());
  const [baseline, setBaseline] = useState<EventFormValues | null>(null);
  useEffect(() => {
    setSaveKey(makeSaveKey());
    if (editingEvId === null) {
      setBaseline(null);
      return;
    }
    const edited = detail.events.find((e) => e.id === editingEvId);
    setBaseline(edited ? eventFormValues(edited) : null);
    // Capture the row's values when editing starts, not on every data refresh (#181): a retry
    // after a lost answer must send the same change payload as the first attempt.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editingEvId]);
  if (editingEvId === null) return null;
  const original = detail.events.find((e) => e.id === editingEvId);
  const baseValues = baseline ?? (original ? eventFormValues(original) : null);
  const evCurrency = original?.currency || detail.holding.currency || "INR";
  const hint = baseValues
    ? eventEditHint(baseValues, evDraft, detail.holding.kind, evCurrency)
    : null;
  const buildPayload = (confirmShortfall?: boolean): EventEditPayload => ({
    ...(baseValues ? editEventChanges(baseValues, evDraft, detail.holding.kind) : evDraft),
    ...(confirmShortfall ? { confirm_shortfall: true } : {}),
    save_key: saveKey,
  });
  return (
                  <form
                    noValidate
                    onSubmit={async (e) => {
                      e.preventDefault();
                      setMutBusy(true);
                      setMutErr(null);
                      setEditShortfall(null);
                      try {
                        await onEditEvent(editingEvId, buildPayload());
                        setSaveKey(makeSaveKey());
                        setEditingEvId(null);
                      } catch (err) {
                        if (err instanceof ApiError && err.status === 409 && err.shortfalls.length > 0) {
                          setEditShortfall({
                            shortfalls: err.shortfalls,
                            message: err.message,
                            eventId: editingEvId,
                          });
                        } else {
                          setMutErr(
                            err instanceof Error ? err.message : "Failed to update transaction"
                          );
                        }
                      } finally {
                        setMutBusy(false);
                      }
                    }}
                    className="p-2.5 rounded-box border border-accent bg-surface space-y-2 text-sm"
                  >
                    <div className="font-semibold">Edit transaction #{editingEvId}</div>
                    <EventEditFields
                      kind={detail.holding.kind}
                      currency={evCurrency}
                      draft={evDraft}
                      setDraft={setEvDraft}
                      originalEventType={baseValues?.event_type ?? evDraft.event_type}
                      isStatementOpening={Boolean(
                        original &&
                          original.event_type === "OPENING_LOT" &&
                          original.statement_units != null
                      )}
                      savedVestShares={Boolean(original?.vested_shares || original?.withheld_shares)}
                      rsuVestOptions={detail.events
                        .filter(
                          (e) =>
                            e.event_type === "RSU_VEST" &&
                            e.rsu_vest_key &&
                            (!original ||
                              (e.owner_pan ?? "") === (original.owner_pan ?? "")) &&
                            !(e.withheld_shares && Number(e.withheld_shares) > 0)
                        )
                        .map((e) => ({
                          key: e.rsu_vest_key as string,
                          label: `${e.trade_date} · ${e.quantity} sh${e.grant_number ? ` · ${e.grant_number}` : ""}`,
                        }))}
                      gridClassName="grid grid-cols-2 gap-x-2 gap-y-1.5"
                    />
                    {hint && (
                      <p className="text-xs text-ink-muted" aria-live="polite">
                        {hint}
                      </p>
                    )}
                    {editShortfall && editShortfall.eventId === editingEvId && (
                      <ShortfallNotice
                        shortfalls={editShortfall.shortfalls}
                        message={editShortfall.message}
                        busy={mutBusy}
                        confirmLabel="Record anyway"
                        onConfirm={async () => {
                          setMutBusy(true);
                          setMutErr(null);
                          try {
                            await onEditEvent(editShortfall.eventId, buildPayload(true));
                            setEditShortfall(null);
                            setEditingEvId(null);
                          } catch (err) {
                            setMutErr(
                              err instanceof Error ? err.message : "Failed to update transaction"
                            );
                          } finally {
                            setMutBusy(false);
                          }
                        }}
                        onCancel={() => setEditShortfall(null)}
                      />
                    )}
                    <div className="flex items-center gap-2">
                      <Button type="submit" variant="primary" size="sm" disabled={mutBusy}>
                        {mutBusy ? "Saving…" : "Save changes"}
                      </Button>
                      <Button
                        size="sm"
                        onClick={() => {
                          setMutErr(null);
                          setEditShortfall(null);
                          setEditingEvId(null);
                        }}
                      >
                        Cancel
                      </Button>
                    </div>
                  </form>
  );
};
