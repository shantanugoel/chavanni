/** Pure grouping/label helpers for the Data Health page (issue #18). */

export interface HealthItemLike {
  key: string;
  code: string;
  label: string;
  explanation: string;
  state?: string;
  category?: string;
  subject?: string;
  subject_kind?: string;
  count?: number;
  value?: string | null;
  value_unknown?: boolean;
  detail?: string | null;
  link_path?: string | null;
  link_label?: string | null;
  instrument_id?: number | null;
  account_id?: number | null;
  account_label?: string | null;
}

export interface HealthItemGroup<T extends HealthItemLike> {
  key: string;
  code: string;
  label: string;
  explanation: string;
  items: T[];
}

/**
 * Group items by reason code, preserving the API's value order: the group whose best item has
 * the highest affected value comes first, and each group's items stay in API order. A new reason
 * code needs no frontend change: its own label/explanation are rendered from the item.
 */
export function groupHealthItems<T extends HealthItemLike>(items: T[]): HealthItemGroup<T>[] {
  const groups: HealthItemGroup<T>[] = [];
  const byCode = new Map<string, HealthItemGroup<T>>();
  for (const item of items) {
    // Keep each item's own explanation: same reason code with a different explanation is its
    // own group, so one question's text never stands for another's.
    const groupKey = `${item.code}\u0000${item.explanation}`;
    let g = byCode.get(groupKey);
    if (!g) {
      g = {
        key: groupKey,
        code: item.code,
        label: item.label,
        explanation: item.explanation,
        items: [],
      };
      byCode.set(groupKey, g);
      groups.push(g);
    }
    g.items.push(item);
  }
  return groups;
}

/** "92.0" -> "92%", "87.7" -> "87.7%"; null stays null (no priced holding -> no percentage). */
export function formatHealthPct(pct: string | null | undefined): string | null {
  if (pct === null || pct === undefined || pct === "") return null;
  const n = Number(pct);
  if (!Number.isFinite(n)) return null;
  const rounded = Math.round(n * 10) / 10;
  const text = Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(1);
  return `${text}%`;
}

export function attentionCountLabel(count: number): string {
  if (count === 1) return "1 thing needs attention";
  return `${count} things need attention`;
}

export function unpricedHoldingsLabel(count: number): string {
  if (count === 0) return "All holdings have a price and are included in this percentage.";
  if (count === 1) return "1 holding has no price and is not counted in this percentage.";
  return `${count} holdings have no price and are not counted in this percentage.`;
}

export function completeHoldingsLabel(complete: number, priced: number): string {
  if (priced === 0) return "";
  if (complete === priced) {
    if (priced === 1) return "The 1 priced holding has complete data.";
    return `All ${priced} priced holdings have complete data.`;
  }
  if (complete === 0) {
    return `None of the ${priced} priced holdings have complete data.`;
  }
  return `${complete} of ${priced} priced holdings ${complete === 1 ? "has" : "have"} complete data.`;
}

export interface LatestOnly<T> {
  /** Accept a request's promise; resolves to its value only when it is still the newest. */
  accept(promise: Promise<T>): Promise<T | null>;
  /** Invalidate every request in flight (for example on logout). */
  cancel(): void;
}

/**
 * Gate responses so only the newest request may call `onValue`. Late answers resolve to null and
 * never overwrite what the current scope or edit already showed.
 */
export function createLatestOnly<T>(onValue: (value: T) => void): LatestOnly<T> {
  let newest = 0;
  return {
    accept(promise: Promise<T>): Promise<T | null> {
      const id = ++newest;
      return promise.then((value) => {
        if (id !== newest) return null;
        onValue(value);
        return value;
      });
    },
    cancel() {
      newest += 1;
    },
  };
}

export function healthItemValueUnknownText(): string {
  return "Value not known";
}

export function coveragePeriodLabel(period: { start: string | null; end: string | null }): string {
  if (period.start && period.end) return `${period.start} – ${period.end}`;
  if (period.end) return `Up to ${period.end}`;
  if (period.start) return `From ${period.start}`;
  return "Dates not stated";
}
