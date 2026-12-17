/**
 * PAN display helpers (issue #30).
 *
 * PANs are masked everywhere by default and only the last four characters show. URLs and query
 * strings never carry a PAN: they use the opaque `pan_id` from `/api/meta`.
 */

const PAN_SHAPED = /(?<![A-Za-z0-9])[A-Za-z]{5}[0-9]{4}[A-Za-z](?![A-Za-z0-9])/g;

/** `ABCDE1234F` → `••••••234F`. */
export function maskPan(pan: string | null | undefined): string {
  const clean = (pan || "").trim();
  if (clean.length <= 4) return "••••";
  return `••••••${clean.slice(-4)}`;
}

/** Mask any PAN-shaped text inside free text, such as a label someone set to a PAN. */
export function maskPanText(text: string | null | undefined): string {
  return (text || "").replace(PAN_SHAPED, (m) => maskPan(m.toUpperCase()));
}

export interface PanLike {
  pan: string;
  pan_id: string;
  label: string;
}

/** Find a PAN entry by its opaque id. */
export function panById<T extends PanLike>(pans: T[], panId: string): T | undefined {
  return panId ? pans.find((p) => p.pan_id === panId) : undefined;
}

/** A label safe to show unmasked: the label (PAN-shaped text masked) plus the masked PAN. */
export function panOptionLabel(p: PanLike): string {
  return `${maskPanText(p.label)} · ${maskPan(p.pan)}`;
}

const PAN_ID = /^p[0-9]{12}$/;
const PAN_SHAPED_EXACT = /^[A-Za-z]{5}[0-9]{4}[A-Za-z]$/;

// URLSearchParams decodes once. Recognize nested escapes when deciding what to strip.
function decodeUrlPart(value: string): string {
  while (value.includes("%")) {
    try {
      const decoded = decodeURIComponent(value);
      if (decoded === value) break;
      value = decoded;
    } catch {
      break;
    }
  }
  return value;
}

function cleanPanParams(raw: string): { panRef: string | null; rest: string | null } {
  let panRef: string | null = null;
  const kept = new URLSearchParams();
  let changed = false;
  for (const [key, value] of new URLSearchParams(raw)) {
    const name = decodeUrlPart(key).toLowerCase();
    if (name === "pan_id" && panRef === null && PAN_ID.test(value.trim())) {
      panRef = value.trim();
    }
    if (name === "pan" || name === "pan_id" || PAN_SHAPED_EXACT.test(decodeUrlPart(value).trim())) {
      changed = true;
    } else {
      kept.append(key, value);
    }
  }
  return { panRef, rest: changed ? kept.toString() : null };
}

/** Extract the opaque scope and remove PAN parameters and PAN-shaped values. */
export function splitPanFromSearch(search: string): { panRef: string | null; search: string } {
  const { panRef, rest } = cleanPanParams(search);
  return { panRef, search: rest === null ? search : rest ? `?${rest}` : "" };
}

/** Clean a fragment while preserving its tab and unrelated parameters. */
export function splitPanFromHash(hash: string): { panRef: string | null; hash: string } {
  const raw = hash.startsWith("#") ? hash.slice(1) : hash;
  const q = raw.indexOf("?");
  if (q < 0) {
    if (PAN_SHAPED_EXACT.test(decodeUrlPart(raw).trim())) return { panRef: null, hash: "" };
    if (!raw.includes("=")) return { panRef: null, hash };
    const { panRef, rest } = cleanPanParams(raw);
    return { panRef, hash: rest === null ? hash : rest ? `#${rest}` : "" };
  }
  const { panRef, rest } = cleanPanParams(raw.slice(q + 1));
  if (rest === null) return { panRef, hash };
  const base = raw.slice(0, q);
  return { panRef, hash: base || rest ? `#${base}${rest ? `?${rest}` : ""}` : "" };
}
