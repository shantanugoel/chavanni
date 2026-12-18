import React from "react";
import type { components } from "../../api/schema";
import { InfoTip } from "./InfoTip";

type QualityDto = components["schemas"]["QualityDto"];

/**
 * The one shared data-quality badge (issue #17). State, labels, explanation, affected counts and
 * the fix link all come from the API, which reads them from core/ledger/quality.py. Exact figures
 * show no badge. Works by hover, keyboard focus and touch through InfoTip's accessible popover.
 */
export interface QualityBadgeProps {
  quality: QualityDto | null | undefined;
  compact?: boolean;
}

function badgeTone(state: string): string {
  if (state === "estimated") {
    return "border-[var(--cv-gold)]/60 bg-[var(--cv-gold-soft)] text-[var(--cv-gold)]";
  }
  return "border-[var(--cv-warning)]/50 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)]";
}

function fullExplanation(quality: QualityDto): string {
  const lines = (quality.reasons ?? []).map((r) => {
    const amount = r.value_unknown || r.value === null ? "affected value not known" : `affected value ₹${r.value}`;
    return `${r.label} (${r.count} ${r.count === 1 ? "item" : "items"}, ${amount}): ${r.note}`;
  });
  const head = quality.note || "";
  if (lines.length === 0) return head;
  return `${head}\n${lines.join("\n")}`;
}

export const QualityBadge: React.FC<QualityBadgeProps> = ({ quality, compact = false }) => {
  if (!quality || quality.state === "exact" || (quality.reasons?.length ?? 0) === 0) return null;
  return (
    <span className="inline-flex align-middle">
      <InfoTip
        label={quality.label}
        explanation={fullExplanation(quality)}
        linkPath={quality.link_path}
        linkLabel={quality.link_label}
      >
        <span
          className={`px-1.5 py-0.5 text-[10.5px] font-semibold rounded-[4px] border whitespace-nowrap ${badgeTone(
            quality.state
          )}`}
        >
          {compact && (quality.reasons?.length ?? 0) > 1
            ? quality.reasons![0].label
            : quality.label}
        </span>
      </InfoTip>
    </span>
  );
};
