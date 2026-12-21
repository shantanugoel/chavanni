import React from "react";
import type { Shortfall } from "../../lib/api";
import { Button } from "../ui/Button";

export interface ShortfallNoticeProps {
  shortfalls: Shortfall[];
  message?: string | null;
  busy?: boolean;
  confirmLabel?: string;
  onConfirm: () => void;
  onCancel: () => void;
}

/**
 * Shown when the API refuses a manual add, edit or delete with HTTP 409 because it would create new
 * unmatched sale units. Lists the shortfall and lets the user confirm it anyway.
 */
export const ShortfallNotice: React.FC<ShortfallNoticeProps> = ({
  shortfalls,
  message,
  busy = false,
  confirmLabel = "Record anyway",
  onConfirm,
  onCancel,
}) => (
  <div
    role="alert"
    className="p-2.5 rounded-md border border-warning bg-warning-soft text-xs space-y-2"
  >
    <div className="font-medium text-warning">
      {message || "This would leave sales with no matching purchase on record."}
    </div>
    <ul className="space-y-1 text-ink">
      {shortfalls.map((s) => (
        <li key={`${s.account_id}-${s.instrument_id}-${s.trade_date}`}>
          <span className="font-medium">{s.instrument_name}</span> · {s.account_label} ·{" "}
          <span className="font-mono">{s.trade_date}</span> ·{" "}
          {Number(s.units_short).toLocaleString("en-IN", { maximumFractionDigits: 4 })} units short
        </li>
      ))}
    </ul>
    <div className="flex items-center gap-2">
      <Button
        disabled={busy}
        onClick={onConfirm}
        variant="warning"
        size="sm"
      >
        {busy ? "Saving…" : confirmLabel}
      </Button>
      <Button
        disabled={busy}
        onClick={onCancel}
        variant="secondary"
        size="sm"
      >
        Cancel
      </Button>
    </div>
  </div>
);
