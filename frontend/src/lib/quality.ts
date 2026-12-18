/** Pure wording/privacy helpers for the one shared data-quality badge (issue #17). */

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
  return text.replace(/₹\s*[\d,]+(?:\.\d+)?/g, "₹••••");
}

/** The model's explanation (not the frontend's wording), masked in privacy mode. */
export function qualityExplanation(quality: QualityLike, privacy: boolean): string {
  const reasons = quality.reasons ?? [];
  if (reasons.length === 0) return maskQualityText(quality.note || "", privacy);
  return reasons
    .map((r) => `${r.label}: ${maskQualityText(r.note || "", privacy)}`)
    .join("\n");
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
