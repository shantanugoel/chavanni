/** Wording for unmatched disposals (a sale or a non-taxable transfer) and cost/date badges. */

export interface DisposalLike {
  event_type?: string | null;
}

export type DisposalNoun = "sale" | "transfer" | "disposal";

export function unmatchedDisposalNoun(items: readonly DisposalLike[]): DisposalNoun {
  const types = items.map((item) => (item.event_type || "").toUpperCase());
  if (types.length > 0 && types.every((t) => t === "TRANSFER_OUT")) return "transfer";
  if (types.every((t) => t !== "TRANSFER_OUT")) return "sale";
  return "disposal";
}

export function unmatchedBadgeLabel(items: readonly DisposalLike[]): string {
  const noun = unmatchedDisposalNoun(items);
  const count = items.length;
  const plural = noun === "disposal" ? "disposals" : `${noun}s`;
  return `${count} unmatched ${count === 1 ? noun : plural}`;
}

export function unmatchedSectionTitle(items: readonly DisposalLike[]): string {
  const noun = unmatchedDisposalNoun(items);
  const title = noun === "transfer" ? "Transfers" : noun === "disposal" ? "Disposals" : "Sales";
  return `${title} with no matching purchase`;
}

export function unmatchedUnitVerb(items: readonly DisposalLike[]): string {
  const noun = unmatchedDisposalNoun(items);
  return noun === "transfer" ? "transferred" : noun === "disposal" ? "disposed" : "sold";
}

export interface QualitySlice {
  reasons: string[];
  note: string | null;
}

/** Cost/date badge reasons only: an unmatched sale is shown in its own section, not this badge. */
export function costQualityReasons(
  reasons: readonly string[] | null | undefined,
  note: string | null | undefined
): QualitySlice {
  const hasUnmatched = !!reasons?.includes("unmatched_disposal");
  return {
    reasons: (reasons ?? []).filter((r) => r !== "unmatched_disposal"),
    note: hasUnmatched ? null : (note ?? null),
  };
}
