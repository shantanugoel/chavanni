/**
 * PAN display helpers (issue #30).
 *
 * PANs are masked everywhere by default and only the last four characters show. URLs and query
 * strings never carry a PAN: they use the opaque `pan_id` from `/api/meta`.
 */

const PAN_ANYWHERE = /[A-Za-z]{5}[0-9]{4}[A-Za-z]/g;
export const PAN_PATTERN = /^[A-Z]{5}[0-9]{4}[A-Z]$/;
let knownPans: string[] = [];

/** Remember the family's PANs so file names mask them however they are spelled. */
export function setKnownPans(pans: Array<string | null | undefined>): void {
  knownPans = Array.from(
    new Set(
      pans
        .map((p) => (p || "").trim().toUpperCase())
        .filter((p) => PAN_PATTERN.test(p))
    )
  );
}

/** `ABCDE1234F` → `••••••234F`. */
export function maskPan(pan: string | null | undefined): string {
  const clean = (pan || "").trim();
  if (clean.length <= 4) return "••••";
  return `••••••${clean.slice(-4)}`;
}

/** Mask any PAN-shaped text inside free text, including a PAN glued inside a longer file name. */
export function maskPanText(text: string | null | undefined): string {
  let out = text || "";
  for (const pan of knownPans) {
    const spelled = pan.split("").join("[^A-Za-z0-9]{0,3}");
    out = out.replace(new RegExp(spelled, "gi"), maskPan(pan));
  }
  return out.replace(PAN_ANYWHERE, (m) => maskPan(m.toUpperCase()));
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

/** An account name with its owner's masked PAN beside it, so two same-named accounts tell apart. */
export function accountNameWithOwner(name: string, ownerPan: string | null | undefined): string {
  return ownerPan ? `${name} (${maskPan(ownerPan)})` : name;
}

const PAN_ID = /^p[0-9]{12}$/;
const PAN_TOKEN = /[A-Za-z]{5}[0-9]{4}[A-Za-z]/;
const MAX_DECODE_ROUNDS = 8;
// Same junk characters as `_PAN_KEY_JUNK` in `src/chavanni/web/security_headers.py`.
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

// Decode percent escapes up to the same cap as the server; the raw text and every intermediate
// round are returned because decoding a `%` next to a PAN can consume its first letters.
function decodeUrlPart(
  raw: string,
  plusAsSpace = true
): { value: string; rounds: string[]; suspicious: boolean } {
  let value = plusAsSpace ? raw.replace(/\+/g, " ") : raw;
  const rounds = [value];
  for (let round = 0; round < MAX_DECODE_ROUNDS; round++) {
    if (!value.includes("%")) return { value, rounds, suspicious: false };
    const decoded = percentDecodeOnce(value);
    if (decoded === value) return { value, rounds, suspicious: false };
    value = decoded;
    rounds.push(value);
  }
  if (value.includes("%") && percentDecodeOnce(value) !== value) {
    return { value, rounds, suspicious: true };
  }
  return { value, rounds, suspicious: false };
}

function containsPanToken(text: string): boolean {
  return PAN_TOKEN.test(text);
}

function hasPanToken(rounds: string[]): boolean {
  return rounds.some(containsPanToken);
}

function normalizedKey(value: string): string {
  return value.toLowerCase().replace(KEY_JUNK, "");
}

function cleanPanParams(raw: string): { panRef: string | null; rest: string | null } {
  let panRef: string | null = null;
  const kept: string[] = [];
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
    const isPanKey = key.rounds.some((round) => normalizedKey(round) === "pan");
    const isPanIdKey = key.rounds.some((round) => normalizedKey(round) === "pan_id");
    if (isPanIdKey && panRef === null && PAN_ID.test(value.value.trim())) {
      panRef = value.value.trim();
    }
    if (isPanKey || isPanIdKey || hasPanToken(key.rounds) || hasPanToken(value.rounds)) {
      changed = true;
      continue;
    }
    // Keep the original raw parameter text; only the check above uses decoded rounds.
    kept.push(field);
  }
  return { panRef, rest: changed ? kept.join("&") : null };
}

/** Extract the opaque scope and remove PAN-like keys and PAN-shaped tokens from the query. */
export function splitPanFromSearch(search: string): { panRef: string | null; search: string } {
  const { panRef, rest } = cleanPanParams(search);
  return { panRef, search: rest === null ? search : rest ? `?${rest}` : "" };
}

function stripPanFromHashBase(rawBase: string): { base: string; changed: boolean } {
  if (!rawBase) return { base: rawBase, changed: false };
  const decoded = decodeUrlPart(rawBase, false);
  if (decoded.suspicious || hasPanToken(decoded.rounds)) {
    return { base: "", changed: true };
  }
  return { base: rawBase, changed: false };
}

function cleanHashBase(rawBase: string): {
  base: string;
  changed: boolean;
  panRef: string | null;
} {
  const stripped = stripPanFromHashBase(rawBase);
  if (stripped.changed) return { base: "", changed: true, panRef: null };
  const { panRef, rest } = cleanPanParams(rawBase);
  if (rest === null) return { base: rawBase, changed: false, panRef };
  return { base: rest, changed: true, panRef };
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
  const cleanedBase = cleanHashBase(raw.slice(0, q));
  const rawQuery = raw.slice(q + 1);
  const { panRef: queryPanRef, rest } = cleanPanParams(rawQuery);
  const panRef = cleanedBase.panRef ?? queryPanRef;
  if (!cleanedBase.changed && rest === null) return { panRef, hash };
  const query = rest === null ? rawQuery : rest;
  const out = `${cleanedBase.base}${query ? `?${query}` : ""}`;
  return { panRef, hash: out ? `#${out}` : "" };
}
