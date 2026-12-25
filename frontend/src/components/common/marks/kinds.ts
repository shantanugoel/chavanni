import type { GlyphName } from "./glyphs";

const EVENTS: Record<string, GlyphName> = {
  BUY: "buy",
  SGB_ISSUE: "buy",
  RSU_VEST: "bonus",
  SELL: "sell",
  REDEMPTION: "sell",
  BUYBACK: "sell",
  DIVIDEND: "dividend",
  DIVIDEND_REINVEST: "dividend",
  INTEREST: "interest",
  CONTRIBUTION: "putIn",
  DEPOSIT: "putIn",
  WITHDRAWAL: "takenOut",
  OPENING_LOT: "opening",
  BONUS: "bonus",
  SPLIT: "split",
  DEMERGER: "split",
  MERGER: "merged",
  VALUATION: "valued",
};

/** Shown often enough to know by sight. The rest keep their word beside the icon. */
export const isEverydayEvent = (eventType: string): boolean =>
  ["BUY", "SELL", "DIVIDEND", "INTEREST"].includes(eventType.toUpperCase());

export function eventKind(eventType: string): GlyphName {
  const type = eventType.toUpperCase();
  if (type.startsWith("SWITCH") || type.startsWith("TRANSFER")) return "moved";
  return EVENTS[type] ?? "other";
}

const ASSETS: Record<string, GlyphName> = {
  mutual_fund: "fund",
  equity: "share",
  etf: "etf",
  sgb: "gold",
  gold: "gold",
  debt: "liquid",
  epf: "pension",
  ppf: "pension",
  nps: "retirement",
  fixed_deposit: "deposit",
};

export function assetKind(kind: string, detail: string | null = null): GlyphName {
  if (/\bgold\b/i.test(detail ?? "")) return ASSETS.gold;
  if (/\b(liquid|debt|gilt|bond|overnight|money market)\b/i.test(detail ?? "") && kind !== "equity") return ASSETS.debt;
  if (/\b(property|flat|land|plot|house)\b/i.test(detail ?? "")) return "property";
  return ASSETS[kind] ?? "asset";
}

/** The asset mix comes with labels, not codes. */
export function bucketGlyph(label: string): GlyphName {
  if (/gold|sgb/i.test(label)) return "gold";
  if (/liquid|debt/i.test(label)) return "liquid";
  if (/nps|retirement/i.test(label)) return "retirement";
  if (/provident|epf|ppf/i.test(label)) return "pension";
  if (/deposit/i.test(label)) return "deposit";
  if (/etf/i.test(label)) return "etf";
  if (/stock|share/i.test(label)) return "share";
  if (/fund/i.test(label)) return "fund";
  return "asset";
}

/** Where a record came from. */
export function sourceGlyph(kind: string): GlyphName {
  const k = kind.toLowerCase();
  if (k.startsWith("manual")) return "byHand";
  if (/tradebook|broker|contract/.test(k)) return "broker";
  if (/mcp|agent|app/.test(k)) return "app";
  if (/mail|imap/.test(k)) return "email";
  return "statement";
}
