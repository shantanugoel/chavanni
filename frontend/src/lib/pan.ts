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
