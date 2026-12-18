import React from "react";
import { InfoTip } from "./InfoTip";

/**
 * Says that a cost or purchase date is unknown, so the figure next to it is left out rather than
 * guessed (issue #13). Reason codes come from the API (`quality_reasons`); #17 will generalise this
 * into the app-wide data-quality badge.
 */
export interface QualityBadgeProps {
  reasons: readonly string[] | null | undefined;
  note?: string | null;
  /** Short label for tight cells, e.g. "Cost unknown" instead of "Cost and date unknown". */
  compact?: boolean;
  align?: "left" | "center" | "right";
}

export function qualityLabel(reasons: readonly string[] | null | undefined): string | null {
  const unmatched = !!reasons?.includes("unmatched_disposal");
  const price = !!reasons?.includes("sale_price_unknown");
  const cost = !!reasons?.includes("cost_unknown");
  const when = !!reasons?.includes("purchase_date_unknown");
  if (unmatched) return "No matching purchase";
  if (price) return "Sale price unknown";
  if (cost && when) return "Cost & date unknown";
  if (cost) return "Cost unknown";
  if (when) return "Purchase date unknown";
  return null;
}

export function qualityExplanation(reasons: readonly string[] | null | undefined, note?: string | null): string {
  const unmatched = !!reasons?.includes("unmatched_disposal");
  const price = !!reasons?.includes("sale_price_unknown");
  const cost = !!reasons?.includes("cost_unknown");
  const when = !!reasons?.includes("purchase_date_unknown");
  if (unmatched) {
    return `${note ? `${note} ` : "No earlier purchase on record — an earlier statement may be missing. "}Gain and tax are left out instead of guessed. Add the earlier purchase or import the missing statement.`;
  }
  if (price) {
    const also =
      cost && when
        ? " The units' cost and purchase date are unknown too."
        : cost
        ? " The units' cost is unknown too."
        : when
        ? " The units' purchase date is unknown too."
        : "";
    return `${note ? `${note} ` : "The statement lists no sale price. "}Gain and tax are left empty instead of guessed.${also}`;
  }
  const missing = cost && when ? "what was paid and when" : cost ? "what was paid" : "when they were bought";
  const effect = cost
    ? "Gain, return and tax are left empty instead of guessed."
    : "Term, XIRR and tax are left empty instead of guessed.";
  const fix = "Open the holding and use “Enter cost & date” to fill it in.";
  return `${note ? `${note} ` : `The statement does not say ${missing}. `}${effect} ${fix}`;
}

export const QualityBadge: React.FC<QualityBadgeProps> = ({ reasons, note, compact = false, align = "center" }) => {
  const label = qualityLabel(reasons);
  if (!label) return null;
  const shown = compact && reasons?.includes("cost_unknown") ? "Cost unknown" : label;
  return (
    <InfoTip label={label} explanation={qualityExplanation(reasons, note)} align={align}>
      <span className="px-1.5 py-0.5 text-[10.5px] font-semibold rounded-[4px] border border-[var(--cv-warning)]/50 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] whitespace-nowrap">
        {shown}
      </span>
    </InfoTip>
  );
};
