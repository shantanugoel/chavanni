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

/** Current Indian financial year (e.g. "YYYY-YY") in IST. */
export function currentFyIst(now: Date = new Date()): string {
  const p = istParts(now);
  const year = Number(p.year);
  const start = Number(p.month) >= 4 ? year : year - 1;
  return `${start}-${String((start + 1) % 100).padStart(2, "0")}`;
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

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** Business date "YYYY-MM-DD" as "16 Dec" (with the year when it is not this IST year). */
export function formatDayMonth(isoDate: string, now: Date = new Date()): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(isoDate);
  if (!m) return isoDate;
  const label = `${Number(m[3])} ${MONTHS[Number(m[2]) - 1]}`;
  return m[1] === istParts(now).year ? label : `${label} ${m[1]}`;
}

/**
 * A sentence with its business dates written as "16 Dec". A date that is part of a longer name, such as
 * "trades_2026-12-16.csv", is left alone.
 */
export function shortenDates(text: string, now: Date = new Date()): string {
  return text.replace(/(?<![\w.-])\d{4}-\d{2}-\d{2}(?![\w-]|\.\w)/g, (d) => formatDayMonth(d, now));
}

/** Stored timestamp as IST "23:30" when it is today in IST, else "16 Dec 23:30". */
export function formatIstTimeOrDay(ts: string, now: Date = new Date()): string {
  const d = parseStored(ts);
  if (!d) return ts;
  const p = istParts(d);
  const time = `${p.hour}:${p.minute}`;
  const day = `${p.year}-${p.month}-${p.day}`;
  return day === todayIst(now) ? time : `${formatDayMonth(day, now)} ${time}`;
}

/** "Prices as of 16 Dec" for a feed's data date, or a plain statement when there is none. */
export function pricesAsOfLabel(dataDate: string | null | undefined): string {
  return dataDate ? `Prices as of ${formatDayMonth(dataDate)}` : "No prices yet";
}

/** "Last checked 23:30" (IST) for when a feed last ran successfully. */
export function lastCheckedLabel(checkedAt: string | null | undefined): string {
  return checkedAt ? `Last checked ${formatIstTimeOrDay(checkedAt)}` : "Never checked";
}
