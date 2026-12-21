/**
 * Dev-only worst-case data. It rewrites API responses where they enter the app (apiJson), so every
 * screen meets the longest and oddest values real users produce, without any screen knowing.
 * Never part of a production build: it is only imported behind import.meta.env.DEV.
 */

export type DevDataMode = "demo" | "worst";

const STORAGE_KEY = "chavanni_dev_data";

export function devDataMode(): DevDataMode {
  const fromUrl = new URLSearchParams(window.location.search).get("data");
  if (fromUrl === "worst" || fromUrl === "demo") localStorage.setItem(STORAGE_KEY, fromUrl);
  return localStorage.getItem(STORAGE_KEY) === "worst" ? "worst" : "demo";
}

export function setDevDataMode(mode: DevDataMode): void {
  localStorage.setItem(STORAGE_KEY, mode);
  const url = new URL(window.location.href);
  url.searchParams.set("data", mode);
  window.location.replace(url);
}

// Real AMFI and NSE names, longest first. Names have no length limit in the database.
const INSTRUMENT_NAMES = [
  "Aditya Birla Sun Life CRISIL IBX 60:40 SDL + AAA PSU Apr 2027 Index Fund - Direct Plan - Income Distribution cum Capital Withdrawal",
  "ITC Ltd",
  "Bharat Bond ETF - April 2032",
  "ICICI Prudential Nifty Private Bank Exchange Traded Fund (formerly ICICI Prudential Bank ETF)",
  "L&T Finance Ltd.",
  "Mahindra & Mahindra Financial Services Limited — Partly Paid-up Equity Shares (Rights Issue 2026)",
];
const MEMBER_LABELS = [
  "Aleksandra Wiśniewska-Kowalczyk (Grandmother)",
  "Jo",
  "सुनीता देवी (माँ)",
  "Venkatanarasimharajuvaripeta Subramanyam",
  "Papa 👴",
];
const ACCOUNT_LABELS = [
  "Kotak Mahindra Asset Management Company Limited · 12345678901/23 (Joint: Aleksandra Wiśniewska-Kowalczyk)",
  "Zerodha · ZRD-A",
  "ICICI Securities · 1204470012345678",
];

const MONEY_KEY =
  /(^|_)(value|values|cost|basis|amount|gain|gains|invested|worth|proceeds|inflow|outflow|net|income|dividend|interest|drag|exemption|headroom|tax|price|nav|fees|charge|loss)($|_)/;
const NOT_MONEY_KEY = /(pct|percent|units|quantity|count|days|date|_at$|code|id$|ratio|rate|weight)/;

const pick = (list: string[], i: number) => list[i % list.length];

/** ₹45.49 Cr becomes ₹4,549 Cr: the largest family ledgers we expect, with every digit group in use. */
const scaleMoney = (v: string) => {
  const n = Number(v);
  return Number.isFinite(n) && v.trim() !== "" ? (n * 1000).toFixed(2) : v;
};

function rewrite(value: unknown, key: string, index: number): unknown {
  if (Array.isArray(value)) return value.map((v, i) => rewrite(v, key, i));
  if (value && typeof value === "object") {
    const o = value as Record<string, unknown>;
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(o)) out[k] = rewrite(v, k, index);
    if (typeof o.name === "string" && ("instrument_id" in o || "isin" in o)) {
      out.name = pick(INSTRUMENT_NAMES, index);
    }
    if (typeof o.instrument_name === "string") out.instrument_name = pick(INSTRUMENT_NAMES, index);
    if (typeof o.label === "string" && ("pan_id" in o || "pan" in o)) {
      out.label = pick(MEMBER_LABELS, index);
    }
    if (typeof o.account_label === "string") out.account_label = pick(ACCOUNT_LABELS, index);
    return out;
  }
  if (typeof value === "string" && MONEY_KEY.test(key) && !NOT_MONEY_KEY.test(key)) {
    return /^-?\d+(\.\d+)?$/.test(value) ? scaleMoney(value) : value;
  }
  if (typeof value === "number" && MONEY_KEY.test(key) && !NOT_MONEY_KEY.test(key)) {
    return value * 1000;
  }
  return value;
}

export function worstCase<T>(body: T): T {
  return rewrite(body, "", 0) as T;
}
