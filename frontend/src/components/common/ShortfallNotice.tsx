import React from "react";
import type { Shortfall } from "../../lib/api";

export interface ShortfallNoticeProps {
  shortfalls: Shortfall[];
  message?: string | null;
  busy?: boolean;
  confirmLabel?: string;
  confirmHint?: string;
  onConfirm: () => void;
  onCancel: () => void;
}

/**
 * Shown when the API refuses a manual add or edit with HTTP 409 because it would create new
 * unmatched sale units. Lists the shortfall and lets the user confirm recording it anyway.
 */
export const ShortfallNotice: React.FC<ShortfallNoticeProps> = ({
  shortfalls,
  message,
  busy = false,
  confirmLabel = "Record anyway",
  confirmHint = "To store the entry as typed anyway, confirm the shortfall; the missing purchase can be imported later.",
  onConfirm,
  onCancel,
}) => (
  <div
    role="alert"
    className="p-2.5 rounded-[6px] border border-[var(--cv-warning)] bg-[var(--cv-warning-soft)] text-[12px] space-y-2"
  >
    <div className="font-semibold text-[var(--cv-warning)]">
      {message || "This would leave sales with no matching purchase on record."}
    </div>
    <ul className="space-y-1 text-[var(--cv-ink)]">
      {shortfalls.map((s) => (
        <li key={`${s.account_id}-${s.instrument_id}-${s.trade_date}`}>
          <span className="font-semibold">{s.instrument_name}</span> · {s.account_label} ·{" "}
          <span className="font-mono-code">{s.trade_date}</span> ·{" "}
          {Number(s.units_short).toLocaleString("en-IN", { maximumFractionDigits: 4 })} units short
        </li>
      ))}
    </ul>
    <p className="text-[11.5px] text-[var(--cv-ink-muted)] leading-snug">
      Add the earlier purchase or import the missing statement. {confirmHint}
    </p>
    <div className="flex items-center gap-2">
      <button
        type="button"
        disabled={busy}
        onClick={onConfirm}
        className="px-2.5 py-1 rounded-[5px] bg-[var(--cv-warning)] text-[var(--cv-warning-ink)] font-semibold disabled:opacity-50"
      >
        {busy ? "Saving…" : confirmLabel}
      </button>
      <button
        type="button"
        disabled={busy}
        onClick={onCancel}
        className="px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface)]"
      >
        Cancel
      </button>
    </div>
  </div>
);
