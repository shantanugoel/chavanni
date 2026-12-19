import type { NavTab } from "../components/shell/AppShell";

export const PERIODS = ["1M", "6M", "1Y", "FY", "CY", "ALL"];

export type OverviewNavigate = (
  tab: NavTab,
  extra?: { panId?: string; instrumentId?: number; inboxTab?: "upload" | "history" | "jobs" }
) => void;

export function fmtCompactInr(val: number, privacy: boolean): string {
  if (privacy) return "₹••••";
  const abs = Math.abs(val);
  const sign = val < 0 ? "−" : "";
  if (abs >= 1e7) return `${sign}₹${(abs / 1e7).toFixed(2)} Cr`;
  if (abs >= 1e5) return `${sign}₹${(abs / 1e5).toFixed(2)} L`;
  if (abs >= 1e3) return `${sign}₹${(abs / 1e3).toFixed(1)}K`;
  return `${sign}₹${abs.toFixed(0)}`;
}

export function truncLabel(s: string, max = 26): string {
  return s.length > max ? `${s.slice(0, max - 1)}…` : s;
}

export function eventTypePillClass(eventType: string): string {
  const t = eventType.toUpperCase();
  if (t === "BUY" || t === "SWITCH_IN" || t === "OPENING_LOT" || t === "SGB_ISSUE" || t === "RSU_VEST") {
    return "border-[var(--cv-gain)]/40 bg-[var(--cv-gain-soft)] text-[var(--cv-gain)]";
  }
  if (t === "SELL" || t === "SWITCH_OUT" || t === "REDEMPTION") {
    return "border-[var(--cv-loss)]/40 bg-[var(--cv-loss-soft)] text-[var(--cv-loss)]";
  }
  if (t === "DIVIDEND" || t === "DIVIDEND_REINVEST" || t === "INTEREST") {
    return "border-[var(--cv-gold)]/45 bg-[var(--cv-gold-soft)] text-[var(--cv-gold)]";
  }
  return "border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[var(--cv-ink-muted)]";
}

export function overviewPalette(themeKey: string): string[] {
  return themeKey === "dark"
    ? ["#38b296", "#dfa74b", "#6fa0c9", "#e07a6d", "#4fc0be", "#a58cd1"]
    : ["#0f5c4d", "#a97524", "#3b6588", "#9e4a3d", "#2c7c7b", "#6e558a"];
}
