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
const PAN_TOKEN = /[A-Za-z]{5}[0-9]{4}[A-Za-z]/;
const PAN_TOKEN_ALL = /[A-Za-z]{5}[0-9]{4}[A-Za-z]/g;
const MAX_DECODE_ROUNDS = 8;
const KEY_JUNK = /[\[\]\u0000;\s]/g;
const utf8Encoder = new TextEncoder();
const utf8Decoder = new TextDecoder();

function percentDecodeOnce(value: string): string {
  if (!value.includes("%")) return value;
  const bytes: number[] = [];
  for (let i = 0; i < value.length; ) {
    const ch = value[i];
    if (
      ch === "%" &&
      i + 2 < value.length &&
      /^[0-9A-Fa-f]{2}$/.test(value.slice(i + 1, i + 3))
    ) {
      bytes.push(parseInt(value.slice(i + 1, i + 3), 16));
      i += 3;
      continue;
    }
    const cp = value.codePointAt(i);
    if (cp === undefined) break;
    const char = String.fromCodePoint(cp);
    for (const byte of utf8Encoder.encode(char)) bytes.push(byte);
    i += char.length;
  }
  return utf8Decoder.decode(new Uint8Array(bytes));
}

// Decode percent escapes up to the same cap as the server; a part still changing past it is
// treated as suspicious and removed from the URL.
function decodeUrlPart(
  raw: string,
  plusAsSpace = true
): { value: string; suspicious: boolean } {
  let value = plusAsSpace ? raw.replace(/\+/g, " ") : raw;
  for (let round = 0; round < MAX_DECODE_ROUNDS; round++) {
    if (!value.includes("%")) return { value, suspicious: false };
    const decoded = percentDecodeOnce(value);
    if (decoded === value) return { value, suspicious: false };
    value = decoded;
  }
  if (value.includes("%") && percentDecodeOnce(value) !== value) {
    return { value, suspicious: true };
  }
  return { value, suspicious: false };
}

function containsPanToken(text: string): boolean {
  return PAN_TOKEN.test(text);
}

function cleanPanParams(raw: string): { panRef: string | null; rest: string | null } {
  let panRef: string | null = null;
  const kept = new URLSearchParams();
  let changed = false;
  const body = raw.startsWith("?") ? raw.slice(1) : raw;
  for (const field of body.split(/[&;]/)) {
    if (!field) continue;
    const eq = field.indexOf("=");
    const rawKey = eq < 0 ? field : field.slice(0, eq);
    const rawValue = eq < 0 ? "" : field.slice(eq + 1);
    const key = decodeUrlPart(rawKey);
    const value = decodeUrlPart(rawValue);
    if (key.suspicious || value.suspicious) {
      changed = true;
      continue;
    }
    const name = key.value.toLowerCase().replace(KEY_JUNK, "");
    if (name === "pan_id" && panRef === null && PAN_ID.test(value.value.trim())) {
      panRef = value.value.trim();
    }
    if (
      name === "pan" ||
      name === "pan_id" ||
      containsPanToken(key.value) ||
      containsPanToken(value.value)
    ) {
      changed = true;
      continue;
    }
    kept.append(key.value, value.value);
  }
  return { panRef, rest: changed ? kept.toString() : null };
}

/** Extract the opaque scope and remove PAN-like keys and PAN-shaped tokens from the query. */
export function splitPanFromSearch(search: string): { panRef: string | null; search: string } {
  const { panRef, rest } = cleanPanParams(search);
  return { panRef, search: rest === null ? search : rest ? `?${rest}` : "" };
}

function stripPanFromHashBase(rawBase: string): { base: string; changed: boolean } {
  if (!rawBase) return { base: rawBase, changed: false };
  const decoded = decodeUrlPart(rawBase, false);
  if (decoded.suspicious) return { base: "", changed: true };
  if (!containsPanToken(decoded.value)) return { base: rawBase, changed: false };
  const base = decoded.value.replace(PAN_TOKEN_ALL, "");
  return { base, changed: true };
}

/** Clean a fragment while preserving its tab and unrelated parameters. */
export function splitPanFromHash(hash: string): { panRef: string | null; hash: string } {
  const raw = hash.startsWith("#") ? hash.slice(1) : hash;
  const q = raw.indexOf("?");
  if (q < 0) {
    if (!raw.includes("=")) {
      const cleaned = stripPanFromHashBase(raw);
      if (!cleaned.changed) return { panRef: null, hash };
      return { panRef: null, hash: cleaned.base ? `#${cleaned.base}` : "" };
    }
    const { panRef, rest } = cleanPanParams(raw);
    return { panRef, hash: rest === null ? hash : rest ? `#${rest}` : "" };
  }
  const cleanedBase = stripPanFromHashBase(raw.slice(0, q));
  const rawQuery = raw.slice(q + 1);
  const { panRef, rest } = cleanPanParams(rawQuery);
  if (!cleanedBase.changed && rest === null) return { panRef, hash };
  const query = rest === null ? rawQuery : rest;
  const out = `${cleanedBase.base}${query ? `?${query}` : ""}`;
  return { panRef, hash: out ? `#${out}` : "" };
}
