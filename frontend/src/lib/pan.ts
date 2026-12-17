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

/**
 * Take a PAN scope (`pan=` or `pan_id=`) out of a location search string such as `?pan=…`.
 * Returns the PAN reference (if any) and the search without it; other parameters are kept.
 */
export function splitPanFromSearch(search: string): { panRef: string | null; search: string } {
  const raw = search.startsWith("?") ? search.slice(1) : search;
  if (!raw) return { panRef: null, search };
  const params = new URLSearchParams(raw);
  if (!params.has("pan") && !params.has("pan_id")) return { panRef: null, search };
  const panRef = params.get("pan_id") || params.get("pan");
  params.delete("pan");
  params.delete("pan_id");
  const rest = params.toString();
  return { panRef: panRef || null, search: rest ? `?${rest}` : "" };
}

/**
 * Take a PAN scope (`pan=` or `pan_id=`) out of a location hash such as `#tax?pan=…&instrument=1`.
 * Returns the PAN reference (if any) and the hash without it; other parameters are kept.
 */
export function splitPanFromHash(hash: string): { panRef: string | null; hash: string } {
  const raw = hash.startsWith("#") ? hash.slice(1) : hash;
  const q = raw.indexOf("?");
  if (q < 0) return { panRef: null, hash };
  const base = raw.slice(0, q);
  const params = new URLSearchParams(raw.slice(q + 1));
  const panRef = params.get("pan_id") || params.get("pan");
  if (!params.has("pan") && !params.has("pan_id")) return { panRef: null, hash };
  params.delete("pan");
  params.delete("pan_id");
  const rest = params.toString();
  return { panRef: panRef || null, hash: `#${base}${rest ? `?${rest}` : ""}` };
}
