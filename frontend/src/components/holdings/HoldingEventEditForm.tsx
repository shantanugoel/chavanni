import React, { useEffect, useState } from "react";
import type { components } from "../../api/schema";
import { ApiError, type Shortfall } from "../../lib/api";
import {
  beforeEpfTaxableStart,
  changedEventFields,
  eventEditHint,
  eventFormValues,
  type EventEditPayload,
  type EventFormValues,
} from "../../lib/eventEdit";
import { ShortfallNotice } from "../common/ShortfallNotice";
import { editEventTypesForKind } from "../../lib/manualAccounts";
import { makeSaveKey } from "../../lib/saveKey";
import { Button } from "../ui/Button";
import { Input, Select } from "../ui/Field";

const EDIT_EVENT_TYPES = [
  "OPENING_LOT",
  "BUY",
  "SELL",
  "SWITCH_IN",
  "SWITCH_IN_MERGER",
  "SEGREGATION",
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
  const hint = baseValues ? eventEditHint(baseValues, evDraft) : null;
  return (
                  <form
                    noValidate
                    onSubmit={async (e) => {
                      e.preventDefault();
                      setMutBusy(true);
                      setMutErr(null);
                      setEditShortfall(null);
                      const payload = baseValues
                        ? { ...changedEventFields(baseValues, evDraft), save_key: saveKey }
                        : { ...evDraft, save_key: saveKey };
                      try {
                        await onEditEvent(editingEvId, payload);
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
                    className="p-2.5 rounded-md border border-accent bg-surface space-y-2 text-xs"
                  >
                    <div className="font-medium">Edit transaction #{editingEvId}</div>
                    <div className="grid grid-cols-2 gap-x-2 gap-y-1.5">
                      <label className="block space-y-0.5">
                        <span className="block text-2xs text-ink-muted">
                          Event type
                        </span>
                        <Select
                          value={evDraft.event_type}
                          onChange={(e) => setEvDraft({ ...evDraft, event_type: e.target.value })}
                          fieldSize="sm"
                          className="w-full"
                        >
                          {editEventTypesForKind(
                            detail.holding.kind,
                            evDraft.event_type,
                            EDIT_EVENT_TYPES,
                            detail.events.some(
                              (ev) =>
                                ev.id === editingEvId &&
                                ev.event_type === "OPENING_LOT" &&
                                ev.statement_units != null
                            )
                          ).map((t) => (
                            <option key={t} value={t}>
                              {t}
                            </option>
                          ))}
                        </Select>
                      </label>
                      <label className="block space-y-0.5">
                        <span className="block text-2xs text-ink-muted">
                          Trade date
                        </span>
                        <Input
                          type="date"
                          required
                          value={evDraft.trade_date}
                          onChange={(e) => setEvDraft({ ...evDraft, trade_date: e.target.value })}
                          fieldSize="sm"
                          className="w-full"
                        />
                      </label>
                      <label className="block space-y-0.5">
                        <span className="block text-2xs text-ink-muted">Units</span>
                        <Input
                          type="text"
                          required
                          placeholder="Units"
                          value={evDraft.quantity}
                          onChange={(e) => setEvDraft({ ...evDraft, quantity: e.target.value })}
                          fieldSize="sm"
                          className="w-full"
                        />
                      </label>
                      <label className="block space-y-0.5">
                        <span className="block text-2xs text-ink-muted">Price</span>
                        <Input
                          type="text"
                          required
                          placeholder="Price"
                          value={evDraft.price}
                          onChange={(e) => setEvDraft({ ...evDraft, price: e.target.value })}
                          fieldSize="sm"
                          className="w-full"
                        />
                      </label>
                      <label className="block space-y-0.5">
                        <span className="block text-2xs text-ink-muted">Amount</span>
                        <Input
                          type="text"
                          required
                          placeholder="Amount"
                          value={evDraft.amount}
                          onChange={(e) => setEvDraft({ ...evDraft, amount: e.target.value })}
                          fieldSize="sm"
                          className="w-full"
                        />
                      </label>
                      <label className="block space-y-0.5">
                        <span className="block text-2xs text-ink-muted">Fees</span>
                        <Input
                          type="text"
                          required
                          placeholder="Fees"
                          value={evDraft.fees}
                          onChange={(e) => setEvDraft({ ...evDraft, fees: e.target.value })}
                          fieldSize="sm"
                          className="w-full"
                        />
                      </label>
                      {detail.holding.kind === "epf" && evDraft.event_type === "CONTRIBUTION" && (
                        <>
                          <label className="block space-y-0.5">
                            <span className="block text-2xs text-ink-muted">
                              Employee amount (₹)
                            </span>
                            <Input
                              type="text"
                              inputMode="decimal"
                              placeholder="Optional"
                              value={evDraft.employee_amount}
                              onChange={(e) =>
                                setEvDraft({ ...evDraft, employee_amount: e.target.value })
                              }
                              fieldSize="sm"
                              className="w-full"
                            />
                          </label>
                          <label className="block space-y-0.5">
                            <span className="block text-2xs text-ink-muted">
                              Employer amount (₹)
                            </span>
                            <Input
                              type="text"
                              inputMode="decimal"
                              placeholder="Optional"
                              value={evDraft.employer_amount}
                              onChange={(e) =>
                                setEvDraft({ ...evDraft, employer_amount: e.target.value })
                              }
                              fieldSize="sm"
                              className="w-full"
                            />
                          </label>
                          <p className="max-w-prose col-span-2 text-2xs text-ink-muted">
                            Employee + employer must add up to the total amount. Leave both empty
                            if unknown; the interest split will be marked estimated.
                          </p>
                        </>
                      )}
                      {detail.holding.kind === "epf" && evDraft.event_type === "OPENING_LOT" && (
                        <>
                          <label className="block space-y-0.5">
                            <span className="block text-2xs text-ink-muted">
                              Part of this balance in the taxable account (₹)
                            </span>
                            <Input
                              type="text"
                              inputMode="decimal"
                              placeholder="Optional; leave blank if unknown"
                              value={evDraft.taxable_corpus}
                              onChange={(e) =>
                                setEvDraft({ ...evDraft, taxable_corpus: e.target.value })
                              }
                              fieldSize="sm"
                              className="w-full"
                            />
                          </label>
                          <p className="max-w-prose col-span-2 text-2xs text-ink-muted">
                            {beforeEpfTaxableStart(evDraft.trade_date)
                              ? "An opening balance before 1 April 2021 is all non-taxable."
                              : "Optional. The part of this opening balance already in the taxable account; leave blank if you don't know, and interest on it will be shown as unknown."}
                          </p>
                        </>
                      )}
                    </div>
                    {hint && (
                      <p className="max-w-prose text-2xs text-ink-muted" aria-live="polite">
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
                            const payload: EventEditPayload = baseValues
                              ? {
                                  ...changedEventFields(baseValues, evDraft),
                                  confirm_shortfall: true,
                                  save_key: saveKey,
                                }
                              : { ...evDraft, confirm_shortfall: true, save_key: saveKey };
                            await onEditEvent(editShortfall.eventId, payload);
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
                      <Button
                        type="submit"
                        disabled={mutBusy}
                        variant="primary"
                        size="sm"
                      >
                        {mutBusy ? "Saving…" : "Save changes"}
                      </Button>
                      <Button
                        onClick={() => {
                          setMutErr(null);
                          setEditShortfall(null);
                          setEditingEvId(null);
                        }}
                        variant="secondary"
                        size="xs"
                      >
                        Cancel
                      </Button>
                    </div>
                  </form>
  );
};
