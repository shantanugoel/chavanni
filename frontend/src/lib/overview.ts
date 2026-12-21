import type { NavTab } from "../components/shell/navigation";
import type { BadgeTone } from "../components/ui/Badge";
import { croreText } from "./indianNumber";

export const PERIODS = ["1M", "6M", "1Y", "5Y", "FY", "CY", "ALL"];

export type OverviewNavigate = (
  tab: NavTab,
  extra?: {
    panId?: string;
    instrumentId?: number;
    inboxTab?: "upload" | "history" | "jobs";
    inboxJob?: string | null;
  }
) => void;

export function fmtCompactInr(val: number, privacy: boolean): string {
  if (privacy) return "₹••••";
  const abs = Math.abs(val);
  const sign = val < 0 ? "−" : "";
  if (abs >= 1e7) return `${sign}₹${croreText(abs)} Cr`;
  if (abs >= 1e5) return `${sign}₹${(abs / 1e5).toFixed(2)} L`;
  if (abs >= 1e3) return `${sign}₹${(abs / 1e3).toFixed(1)}K`;
  return `${sign}₹${abs.toFixed(0)}`;
}

export function truncLabel(s: string, max = 26): string {
  return s.length > max ? `${s.slice(0, max - 1)}…` : s;
}

export function eventTypeTone(eventType: string): BadgeTone {
  const t = eventType.toUpperCase();
  if (t === "BUY" || t === "SWITCH_IN" || t === "OPENING_LOT" || t === "SGB_ISSUE" || t === "RSU_VEST") {
    return "positive";
  }
  if (t === "SELL" || t === "SWITCH_OUT" || t === "REDEMPTION") return "negative";
  if (t === "DIVIDEND" || t === "DIVIDEND_REINVEST" || t === "INTEREST") return "warning";
  return "neutral";
}

export function overviewPalette(): string[] {
  return [1, 2, 3, 4, 5, 6].map((n) => `var(--cv-chart-${n})`);
}
