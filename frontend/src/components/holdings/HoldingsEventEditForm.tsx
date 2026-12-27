import React, { useEffect, useState } from "react";
import { ApiError } from "../../lib/api";
import {
  editEventChanges,
  eventEditSavedMessage,
  eventFormValues,
  type EventEditPayload,
} from "../../lib/eventEdit";
import { QualityBadge } from "../common/QualityBadge";
import { ShortfallNotice } from "../common/ShortfallNotice";
import { makeSaveKey } from "../../lib/saveKey";
import type { HoldingsEventsState } from "../../hooks/useHoldingsEvents";
import { hasQualityBadge } from "../../lib/quality";
import { Button, Card } from "../ui";
import { EventEditFields } from "./EventEditFields";


export const HoldingsEventEditForm: React.FC<{
  ev: HoldingsEventsState;
  onEditEvent: (eventId: number, payload: EventEditPayload) => Promise<void>;
}> = ({ ev, onEditEvent }) => {
  const {
    editingEv,
    editDraft,
    setEditDraft,
    editHint,
    editShortfall,
    setEditShortfall,
    actionBusy,
    setActionBusy,
    setActionErr,
    setActionMsg,
    setEditingEv,
  } = ev;
  const [saveKey, setSaveKey] = useState(() => makeSaveKey());
  useEffect(() => {
    setSaveKey(makeSaveKey());
  }, [editingEv?.id]);
  if (!editingEv) return null;
  const saveEdit = async (eventId: number, confirmShortfall?: boolean) => {
    const original = eventFormValues(editingEv);
    const payload: EventEditPayload = {
      ...editEventChanges(original, editDraft, editingEv.instrument_kind),
      ...(confirmShortfall ? { confirm_shortfall: true } : {}),
      save_key: saveKey,
    };
    await onEditEvent(eventId, payload);
    setActionMsg(
      eventEditSavedMessage(
        original,
        editDraft,
        eventId,
        editingEv.instrument_name,
        editingEv.instrument_kind
      )
    );
  };
  return (
            <Card as="form"
              noValidate
              onSubmit={async (e) => {
                e.preventDefault();
                setActionBusy(true);
                setActionErr(null);
                setEditShortfall(null);
                try {
                  await saveEdit(editingEv.id);
                  setSaveKey(makeSaveKey());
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
              className="p-3.5 border-accent space-y-2.5 text-base"
            >
              <div className="font-semibold">
                Edit transaction #{editingEv.id} · {editingEv.instrument_name}
              </div>
              {hasQualityBadge(editingEv.quality) && (
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <QualityBadge quality={editingEv.quality} subject="Transaction" compact />
                  {(!editingEv.cost_known || !editingEv.acquired_known) && (
                    <span className="text-ink-muted">
                      Changing the amount here does not mark it as known.
                    </span>
                  )}
                </div>
              )}
              <EventEditFields
                kind={editingEv.instrument_kind}
                currency={editingEv.currency}
                draft={editDraft}
                setDraft={setEditDraft}
                originalEventType={editingEv.event_type}
                isStatementOpening={
                  editingEv.event_type === "OPENING_LOT" && editingEv.statement_units != null
                }
                savedVestShares={Boolean(editingEv.vested_shares || editingEv.withheld_shares)}
                rsuVestOptions={(ev.allEvents ?? [])
                  .filter(
                    (e) =>
                      e.event_type === "RSU_VEST" &&
                      e.rsu_vest_key &&
                      e.instrument_id === editingEv.instrument_id &&
                      (e.owner_pan ?? "") === (editingEv.owner_pan ?? "") &&
                      !(e.withheld_shares && Number(e.withheld_shares) > 0)
                  )
                  .map((e) => ({
                    key: e.rsu_vest_key as string,
                    label: `${e.trade_date} · ${e.quantity} sh${e.grant_number ? ` · ${e.grant_number}` : ""}`,
                  }))}
                gridClassName="grid grid-cols-2 md:grid-cols-6 gap-2"
                taxableCorpusFieldClassName="col-span-2 md:col-span-3"
              />
              {editHint && (
                <p className="text-xs text-ink-muted" aria-live="polite">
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
                      await saveEdit(editShortfall.eventId, true);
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
                <Button type="submit" variant="primary" disabled={actionBusy}>
                  {actionBusy ? "Saving…" : "Save changes"}
                </Button>
                <Button
                  onClick={() => {
                    setEditingEv(null);
                    setActionErr(null);
                    setEditShortfall(null);
                  }}
                >
                  Cancel
                </Button>
              </div>
            </Card>
  );
};
