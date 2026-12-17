// One place for India (IST, Asia/Kolkata) dates in the UI.
// Business dates are IST calendar dates, never the UTC date from `toISOString()`: between 00:00 and
// 05:30 IST the UTC date is still yesterday. Backend timestamps are stored in UTC.

const IST_ZONE = "Asia/Kolkata";

const PARTS = new Intl.DateTimeFormat("en-CA", {
  timeZone: IST_ZONE,
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

function istParts(d: Date): Record<string, string> {
  const out: Record<string, string> = {};
  for (const p of PARTS.formatToParts(d)) out[p.type] = p.value;
  return out;
}

/** Today's calendar date in IST as YYYY-MM-DD (for default values of date inputs). */
export function todayIst(now: Date = new Date()): string {
  const p = istParts(now);
  return `${p.year}-${p.month}-${p.day}`;
}

// Backend timestamps without an offset are UTC.
function parseStored(ts: string): Date | null {
  const hasZone = /(Z|[+-]\d{2}:?\d{2})$/i.test(ts);
  const d = new Date(hasZone ? ts : `${ts.replace(" ", "T")}Z`);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** Stored timestamp as "YYYY-MM-DD HH:mm IST" (or with seconds). Unparseable input is returned as is. */
export function formatIst(ts: string, opts: { seconds?: boolean } = {}): string {
  const d = parseStored(ts);
  if (!d) return ts;
  const p = istParts(d);
  const time = `${p.hour}:${p.minute}${opts.seconds ? `:${p.second}` : ""}`;
  return `${p.year}-${p.month}-${p.day} ${time} IST`;
}

/** IST calendar date (YYYY-MM-DD) of a stored timestamp. */
export function formatIstDate(ts: string): string {
  const d = parseStored(ts);
  if (!d) return ts;
  const p = istParts(d);
  return `${p.year}-${p.month}-${p.day}`;
}
