import React, { useState } from "react";
import type { components } from "../../api/schema";
import { derivedPriceHint, rupeesInput, type EventEditPayload } from "../../lib/eventEdit";
import { makeSaveKey } from "../../lib/saveKey";
import { ACQUIRED_ON_EVENT_TYPES } from "../../lib/holdingsPanel";
import { Button } from "../ui/Button";
import { Input } from "../ui/Field";

type RecentEventDto = components["schemas"]["RecentEventDto"];

interface CostEntryFormProps {
  event: RecentEventDto;
  privacy: boolean;
  busy: boolean;
  onSubmit: (payload: EventEditPayload) => Promise<void>;
  onCancel: () => void;
}

/**
 * Lets the user enter what they paid and when, for units a statement listed without either.
 * Saves through the append-only event edit (a reversal plus a corrected row).
 */
export const CostEntryForm: React.FC<CostEntryFormProps> = ({ event, busy, onSubmit, onCancel }) => {
  const dateField = ACQUIRED_ON_EVENT_TYPES.has(event.event_type);
  const [cost, setCost] = useState(event.cost_known ? event.amount : "");
  const [charges, setCharges] = useState(event.cost_known ? event.fees : "0");
  const [acquiredOn, setAcquiredOn] = useState(event.acquired_on || "");
  const [err, setErr] = useState<string | null>(null);
  const [saveKey] = useState(() => makeSaveKey());
  const units = Number.isFinite(Number(event.quantity)) ? Number(event.quantity).toLocaleString("en-IN", { maximumFractionDigits: 4 }) : event.quantity;
  const costHint = derivedPriceHint(cost, event.quantity);
  return (
    <form
      noValidate
      onSubmit={async (e) => {
        e.preventDefault();
        setErr(null);
        const payload: EventEditPayload = {};
        if (cost.trim()) {
          payload.amount = rupeesInput(cost);
          payload.fees = rupeesInput(charges.trim() ? charges : "0");
          payload.cost_known = true;
        }
        if (dateField && acquiredOn) payload.acquired_on = acquiredOn;
        if (Object.keys(payload).length === 0) {
          setErr("Enter the cost, the purchase date, or both.");
          return;
        }
        payload.save_key = saveKey;
        try {
          await onSubmit(payload);
        } catch (ex) {
          setErr(ex instanceof Error ? ex.message : "Failed to save cost and date");
        }
      }}
      className="p-2.5 rounded-md border border-warning/60 bg-surface space-y-2 text-xs"
    >
      <div className="font-medium">Enter cost &amp; purchase date</div>
      <p className="max-w-prose text-xs text-ink-muted leading-snug">
        For the {units} units recorded on {event.trade_date} ({event.account_label}). Use the total you paid
        for all of them, from your contract notes or broker statement.
        {" "}Leave a field empty if you don't know it yet.
      </p>
      {err && (
        <div
          role="alert"
          className="p-2 rounded-sm border border-error bg-error-soft text-error"
        >
          {err}
        </div>
      )}
      <div className={`grid gap-1.5 ${dateField ? "grid-cols-1 sm:grid-cols-3" : "grid-cols-2"}`}>
        {dateField && (
          <label className="space-y-0.5">
            <span className="block text-2xs text-ink-muted">Purchase date</span>
            <Input
              type="date"
              value={acquiredOn}
              onChange={(e) => setAcquiredOn(e.target.value)}
              fieldSize="sm"
              className="w-full"
            />
          </label>
        )}
        <label className="space-y-0.5">
          <span className="block text-2xs text-ink-muted">Total cost (₹)</span>
          <Input
            type="text"
            inputMode="decimal"
            placeholder="e.g. 15000.00"
            value={cost}
            onChange={(e) => setCost(e.target.value)}
            fieldSize="sm"
            className="w-full"
          />
        </label>
        <label className="space-y-0.5">
          <span className="block text-2xs text-ink-muted">Charges (₹)</span>
          <Input
            type="text"
            inputMode="decimal"
            value={charges}
            onChange={(e) => setCharges(e.target.value)}
            fieldSize="sm"
            className="w-full"
          />
        </label>
      </div>
      {costHint && (
        <p className="max-w-prose text-2xs text-ink-muted" aria-live="polite">
          {costHint}
        </p>
      )}
      <div className="flex items-center gap-2">
        <Button
          type="submit"
          disabled={busy}
          variant="primary"
          size="sm"
        >
          {busy ? "Saving…" : "Save cost & date"}
        </Button>
        <Button onClick={onCancel} variant="secondary" size="xs">
          Cancel
        </Button>
      </div>
    </form>
  );
};
