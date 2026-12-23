/** Pure wording/privacy helpers for the one shared data-quality badge (issue #17). */

import { maskForeignText } from "./privacy.ts";

export interface QualityReasonLike {
  code?: string;
  label: string;
  note: string;
  count?: number;
  value?: string | null;
  value_unknown?: boolean;
  link_path?: string | null;
  link_label?: string | null;
}

export interface QualityLike {
  state: string;
  label: string;
  note?: string | null;
  link_path?: string | null;
  link_label?: string | null;
  reasons?: QualityReasonLike[] | null;
}

/** Hide every rupee amount in a quality sentence, including from screen readers. */
export function maskQualityText(text: string, privacy: boolean): string {
  if (!privacy) return text;
  return maskForeignText(text).replace(/₹\s*[\d,]+(?:\.\d+)?/g, "₹••••");
}

/** The model's explanation (not the frontend's wording), masked in privacy mode. */
export function qualityExplanation(quality: QualityLike, privacy: boolean): string {
  const reasons = quality.reasons ?? [];
  if (reasons.length === 0) return maskQualityText(quality.note || "", privacy);
  return reasons
    .map((r) => `${r.label}: ${maskQualityText(r.note || "", privacy)}`)
    .join("\n");
}

function compactInr(value: number): string {
  if (value >= 1e7) return `₹${(value / 1e7).toFixed(2)} Cr`;
  if (value >= 1e5) return `₹${(value / 1e5).toFixed(2)} L`;
  if (value >= 1e3) return `₹${(value / 1e3).toFixed(1)}K`;
  return `₹${value.toFixed(0)}`;
}

/**
 * One short line for a banner: how many inputs are affected, their total value where every
 * reason has one, and the reason labels. Full explanations stay in the badge tooltip.
 */
export function qualityBrief(quality: QualityLike, privacy: boolean): string {
  const reasons = quality.reasons ?? [];
  if (reasons.length === 0) return maskQualityText(quality.note || "", privacy);
  let count = 0;
  let allKnown = true;
  let total = 0;
  const labels: string[] = [];
  for (const r of reasons) {
    count += r.count ?? 1;
    if (r.value === undefined || r.value === null || r.value === "" || r.value_unknown) {
      allKnown = false;
    } else {
      total += Number(r.value) || 0;
    }
    const label = (r.label || "").trim().toLowerCase();
    if (label && !labels.includes(label)) labels.push(label);
  }
  const value = allKnown && total > 0 ? ` · ${privacy ? "₹••••" : compactInr(total)}` : "";
  const noun = count === 1 ? "item" : "items";
  return `${count} ${noun}${value}: ${labels.join(", ")}.`;
}

/** The model's summary sentences, masked in privacy mode. */
export function qualitySummaryText(quality: QualityLike, privacy: boolean): string {
  return maskQualityText(quality.note || "", privacy);
}

/** Accessible name for the badge's button: says which figure the badge is for. */
export function qualityBadgeAriaLabel(subject: string, quality: QualityLike): string {
  return `Explain ${subject}: ${quality.label}`;
}

/** True when the badge has something to show (exact and empty figures show no badge). */
export function hasQualityBadge(quality: QualityLike | null | undefined): boolean {
  if (!quality || quality.state === "exact") return false;
  return (quality.reasons?.length ?? 0) > 0;
}

export function qualityLinkLabel(quality: QualityLike): string | null {
  return quality.link_path ? quality.link_label || "Open the fix" : null;
}
