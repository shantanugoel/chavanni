import { fmtCompactInr } from "./overview.ts";
import { maskInrText } from "./privacy.ts";
import { plainTaxNote } from "./tax.ts";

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
  groups?: { left_out: boolean; count: number; value: string | null; labels: string[] }[] | null;
}

/** Hide every money amount in a quality sentence, including from screen readers. */
export function maskQualityText(text: string, privacy: boolean): string {
  const plain = plainTaxNote(text);
  if (!privacy) return plain;
  return maskInrText(plain);
}

/** The model's explanation (not the frontend's wording), masked in privacy mode. */
export function qualityExplanation(quality: QualityLike, privacy: boolean): string {
  const reasons = quality.reasons ?? [];
  if (reasons.length === 0) return maskQualityText(quality.note || "", privacy);
  return reasons
    .map((r) => `${r.label}: ${maskQualityText(r.note || "", privacy)}`)
    .join("\n");
}

/**
 * Short lines for a banner: what the figure leaves out, and what it counts without being
 * verified. The backend counts each sale or entry once, whatever its reasons. Full
 * explanations stay in the badge tooltip.
 */
export function qualityBrief(quality: QualityLike, privacy: boolean, noun = { one: "sale", many: "sales" }): string[] {
  const groups = quality.groups ?? [];
  if (groups.length === 0) return [maskQualityText(quality.note || "", privacy)];
  return groups.map((g) => {
    const items = `${g.count} ${g.count === 1 ? noun.one : noun.many}`;
    const value = g.value == null ? "" : ` · ${fmtCompactInr(Number(g.value), privacy)}`;
    const treated = g.left_out ? "left out of this estimate" : "counted, but the figure may change";
    const why = [...new Set(g.labels.map((label) => label.trim().toLowerCase()))].join(", ");
    return `${items}${value} ${treated}: ${why}.`;
  });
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
