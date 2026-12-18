import * as echarts from "echarts";
import {
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Info,
  Plus,
  RefreshCw,
  ShieldCheck,
  TrendingDown,
  TrendingUp,
  Upload,
  X,
} from "lucide-react";
import React, { useEffect, useMemo, useRef, useState } from "react";
import type { components } from "../api/schema";
import { LedgerChart } from "../charts/LedgerChart";
import { readChartTokens } from "../charts/theme";
import { InfoTip } from "../components/common/InfoTip";
import { Money, ReturnBadge } from "../components/money/Money";
import type { NavTab } from "../components/shell/AppShell";
import { formatDayMonth, lastCheckedLabel, pricesAsOfLabel } from "../lib/istDate";

type OverviewResponse = components["schemas"]["OverviewResponse"];

export interface OverviewPageProps {
  data: OverviewResponse;
  privacy: boolean;
  themeKey: string;
  selectedPeriod: string;
  onSelectPeriod: (period: string) => void;
  onNavigate: (
    tab: NavTab,
    extra?: { panId?: string; instrumentId?: number; inboxTab?: "upload" | "history" | "jobs" }
  ) => void;
  onOpenManual: () => void;
  onDismissNote: (noteKey: string, action: "dismiss" | "snooze") => void;
  onSyncAll: () => void;
  syncing: boolean;
}

const PERIODS = ["1M", "6M", "1Y", "FY", "CY", "ALL"];

function maskInrText(text: string): string {
  return text.replace(/₹\s*[\d,]+(?:\.\d+)?(?:\s*(?:Cr|L|K)\b)?/g, "₹••••");
}

function fmtCompactInr(val: number, privacy: boolean): string {
  if (privacy) return "₹••••";
  const abs = Math.abs(val);
  const sign = val < 0 ? "−" : "";
  if (abs >= 1e7) return `${sign}₹${(abs / 1e7).toFixed(2)} Cr`;
  if (abs >= 1e5) return `${sign}₹${(abs / 1e5).toFixed(2)} L`;
  if (abs >= 1e3) return `${sign}₹${(abs / 1e3).toFixed(1)}K`;
  return `${sign}₹${abs.toFixed(0)}`;
}

function truncLabel(s: string, max = 26): string {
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

export const OverviewPage: React.FC<OverviewPageProps> = ({
  data,
  privacy,
  themeKey,
  selectedPeriod,
  onSelectPeriod,
  onNavigate,
  onOpenManual,
  onDismissNote,
  onSyncAll,
  syncing,
}) => {
  const series = data.twr_series;
  const [perfMode, setPerfMode] = useState<"twr" | "wealth">("twr");
  const [breakdownMode, setBreakdownMode] = useState<"cap" | "sector">("cap");
  const [freshnessExpanded, setFreshnessExpanded] = useState(false);
  const [assetShowTable, setAssetShowTable] = useState(false);
  const [capShowTable, setCapShowTable] = useState(false);
  const [topHoldingsShowTable, setTopHoldingsShowTable] = useState(false);
  const donutRef = useRef<HTMLDivElement | null>(null);

  const assetMix = useMemo(() => data.asset_mix || [], [data.asset_mix]);
  const capMix = useMemo(() => data.market_cap_mix || [], [data.market_cap_mix]);
  const sectorMix = useMemo(() => data.sector_mix || [], [data.sector_mix]);
  const topHoldings = useMemo(() => data.top_holdings || [], [data.top_holdings]);
  const topGainers = useMemo(() => data.top_gainers || [], [data.top_gainers]);
  const topLosers = useMemo(() => data.top_losers || [], [data.top_losers]);
  const monthlyCfs = useMemo(() => data.monthly_cashflows || [], [data.monthly_cashflows]);

  const benchmarkDiffPp =
    data.twr_pct !== null && data.benchmark_twr_pct !== null
      ? Number(data.twr_pct) - Number(data.benchmark_twr_pct)
      : null;
  const dayChangeDates = data.day_change_dates ?? [];

  const net12mInflow = useMemo(
    () => monthlyCfs.reduce((sum, m) => sum + Number(m.net || 0), 0),
    [monthlyCfs]
  );

  // Palette swatches matching chart theme
  const assetPalette =
    themeKey === "dark"
      ? ["#38b296", "#dfa74b", "#6fa0c9", "#e07a6d", "#4fc0be", "#a58cd1"]
      : ["#0f5c4d", "#a97524", "#3b6588", "#9e4a3d", "#2c7c7b", "#6e558a"];

  // Standalone Asset Mix ECharts Donut (legend rendered as clean custom table beside it)
  useEffect(() => {
    if (assetShowTable || !donutRef.current || assetMix.length === 0) return;
    const el = donutRef.current;
    const chart = echarts.init(el, undefined, { renderer: "svg" });
    const tokens = readChartTokens();
    chart.setOption({
      color: tokens.palette,
      tooltip: {
        trigger: "item",
        backgroundColor: tokens.surfaceRaised,
        borderColor: tokens.rule,
        textStyle: { color: tokens.ink, fontSize: 12 },
        formatter: (params: unknown) => {
          const p = params as { name: string; value: number; percent: number };
          return `<strong>${p.name}</strong><br/>${fmtCompactInr(Number(p.value || 0), privacy)} (${p.percent}%)`;
        },
      },
      series: [
        {
          name: "Asset Mix",
          type: "pie",
          radius: ["58%", "84%"],
          center: ["50%", "50%"],
          label: { show: false },
          itemStyle: { borderColor: tokens.surfaceRaised, borderWidth: 2 },
          data: assetMix.map((s) => ({ name: s.label, value: Number(s.value) })),
        },
      ],
    });
    const ro = new ResizeObserver(() => chart.resize());
    ro.observe(el);
    return () => {
      ro.disconnect();
      chart.dispose();
    };
  }, [assetMix, assetShowTable, themeKey, privacy]);

  // 1. Hero Chart: Returns vs Nifty 50 (%) OR Wealth Growth (₹)
  const heroChartOption = useMemo(
    () => (tokens: ReturnType<typeof readChartTokens>) => {
      const areaGrad = new echarts.graphic.LinearGradient(0, 0, 0, 1, [
        { offset: 0, color: tokens.isDark ? "rgba(56,178,150,0.22)" : "rgba(15,92,77,0.16)" },
        { offset: 1, color: tokens.isDark ? "rgba(56,178,150,0.0)" : "rgba(15,92,77,0.0)" },
      ]);

      if (perfMode === "wealth") {
        return {
          tooltip: {
            trigger: "axis" as const,
            backgroundColor: tokens.surfaceRaised,
            borderColor: tokens.rule,
            textStyle: { color: tokens.ink, fontSize: 12 },
            valueFormatter: (val: unknown) =>
              typeof val === "number" ? fmtCompactInr(val, privacy) : String(val ?? "—"),
          },
          legend: {
            top: 0,
            right: 0,
            textStyle: { color: tokens.inkMuted, fontSize: 11 },
          },
          grid: { left: 68, right: 16, top: 32, bottom: 26 },
          xAxis: {
            type: "category" as const,
            data: series.map((p) => p.as_of),
            axisLine: { lineStyle: { color: tokens.rule } },
            axisLabel: { color: tokens.inkMuted, fontSize: 11 },
          },
          yAxis: {
            type: "value" as const,
            axisLabel: {
              color: tokens.inkMuted,
              fontSize: 11,
              formatter: (v: number) => fmtCompactInr(v, privacy),
            },
            splitLine: { lineStyle: { color: tokens.rule, type: "dashed" as const } },
          },
          series: [
            {
              name: "Portfolio Value",
              type: "line" as const,
              smooth: false,
              showSymbol: false,
              lineStyle: { color: tokens.accent, width: 2.2 },
              itemStyle: { color: tokens.accent },
              areaStyle: { color: areaGrad },
              data: series.map((p) => Number(p.portfolio_value)),
            },
            {
              name: "Net Invested",
              type: "line" as const,
              smooth: false,
              showSymbol: false,
              lineStyle: { color: tokens.inkMuted, width: 1.6, type: "dashed" as const },
              itemStyle: { color: tokens.inkMuted },
              data: series.map((p) => Number(p.invested)),
            },
          ],
        };
      }

      return {
        tooltip: {
          trigger: "axis" as const,
          backgroundColor: tokens.surfaceRaised,
          borderColor: tokens.rule,
          textStyle: { color: tokens.ink, fontSize: 12 },
          valueFormatter: (val: unknown) =>
            typeof val === "number"
              ? `${val >= 0 ? "+" : "−"}${Math.abs(val).toFixed(1)}%`
              : "—",
        },
        legend: {
          top: 0,
          right: 0,
          textStyle: { color: tokens.inkMuted, fontSize: 11 },
        },
        grid: { left: 52, right: 16, top: 32, bottom: 26 },
        xAxis: {
          type: "category" as const,
          data: series.map((p) => p.as_of),
          axisLine: { lineStyle: { color: tokens.rule } },
          axisLabel: { color: tokens.inkMuted, fontSize: 11 },
        },
        yAxis: {
          type: "value" as const,
          axisLabel: { color: tokens.inkMuted, fontSize: 11, formatter: "{value}%" },
          splitLine: { lineStyle: { color: tokens.rule, type: "dashed" as const } },
        },
        series: [
          {
            name: "Portfolio TWR",
            type: "line" as const,
            smooth: false,
            showSymbol: false,
            lineStyle: { color: tokens.accent, width: 2.4 },
            itemStyle: { color: tokens.accent },
            areaStyle: { color: areaGrad },
            data: series.map((p) => (p.twr_pct !== null ? Number(p.twr_pct) : null)),
          },
          {
            name: "Nifty 50 TRI",
            type: "line" as const,
            smooth: false,
            connectNulls: true,
            showSymbol: false,
            lineStyle: { color: tokens.gold, width: 1.8, type: "dashed" as const },
            itemStyle: { color: tokens.gold },
            data: series.map((p) => (p.benchmark_pct !== null ? Number(p.benchmark_pct) : null)),
          },
        ],
      };
    },
    [series, perfMode, privacy]
  );

  // 2. Sector Horizontal Bars (when breakdownMode === "sector")
  const sectorBarOption = useMemo(
    () => (tokens: ReturnType<typeof readChartTokens>) => {
      const rows = [...sectorMix].reverse();
      return {
        tooltip: {
          trigger: "axis" as const,
          backgroundColor: tokens.surfaceRaised,
          borderColor: tokens.rule,
          textStyle: { color: tokens.ink, fontSize: 12 },
          formatter: (params: unknown) => {
            const arr = params as Array<{ name: string; value: number }>;
            const p = arr[0];
            if (!p) return "";
            const found = sectorMix.find((s) => s.label === p.name);
            return `<strong>${found?.label || p.name}</strong><br/>${p.value}% (${fmtCompactInr(Number(found?.value || 0), privacy)})`;
          },
        },
        grid: { left: 132, right: 38, top: 6, bottom: 20 },
        xAxis: {
          type: "value" as const,
          axisLabel: { color: tokens.inkMuted, fontSize: 10, formatter: "{value}%" },
          splitLine: { lineStyle: { color: tokens.rule, type: "dashed" as const } },
        },
        yAxis: {
          type: "category" as const,
          data: rows.map((s) => truncLabel(s.label, 20)),
          axisLine: { lineStyle: { color: tokens.rule } },
          axisLabel: { color: tokens.ink, fontSize: 11 },
        },
        series: [
          {
            name: "Sector Weight %",
            type: "bar" as const,
            barMaxWidth: 14,
            itemStyle: { color: tokens.accent, borderRadius: [0, 4, 4, 0] },
            label: {
              show: true,
              position: "right" as const,
              color: tokens.inkMuted,
              fontSize: 10,
              formatter: "{c}%",
            },
            data: rows.map((s) => Number(s.pct)),
          },
        ],
      };
    },
    [sectorMix, privacy]
  );

  // 3. Monthly Cashflow Pace (Last 12 Months)
  const monthlyCashflowOption = useMemo(
    () => (tokens: ReturnType<typeof readChartTokens>) => ({
      tooltip: {
        trigger: "axis" as const,
        backgroundColor: tokens.surfaceRaised,
        borderColor: tokens.rule,
        textStyle: { color: tokens.ink, fontSize: 12 },
        valueFormatter: (val: unknown) =>
          typeof val === "number" ? fmtCompactInr(Math.abs(val), privacy) : "—",
      },
      legend: {
        top: 0,
        right: 0,
        textStyle: { color: tokens.inkMuted, fontSize: 11 },
      },
      grid: { left: 62, right: 12, top: 28, bottom: 24 },
      xAxis: {
        type: "category" as const,
        data: monthlyCfs.map((m) => m.label),
        axisLine: { lineStyle: { color: tokens.rule } },
        axisLabel: { color: tokens.inkMuted, fontSize: 10 },
      },
      yAxis: {
        type: "value" as const,
        axisLabel: {
          color: tokens.inkMuted,
          fontSize: 10,
          formatter: (v: number) => fmtCompactInr(v, privacy),
        },
        splitLine: { lineStyle: { color: tokens.rule, type: "dashed" as const } },
      },
      series: [
        {
          name: "Inflows",
          type: "bar" as const,
          stack: "cf",
          barMaxWidth: 16,
          itemStyle: { color: tokens.gain, borderRadius: [3, 3, 0, 0] },
          data: monthlyCfs.map((m) => Number(m.inflow)),
        },
        {
          name: "Outflows",
          type: "bar" as const,
          stack: "cf",
          barMaxWidth: 16,
          itemStyle: { color: tokens.loss, borderRadius: [0, 0, 3, 3] },
          data: monthlyCfs.map((m) => -Number(m.outflow)),
        },
      ],
    }),
    [monthlyCfs, privacy]
  );

  const staleChips = data.freshness_chips.filter((c) => c.stale);
  const freshCount = data.freshness_chips.length - staleChips.length;

  // Empty-state Onboarding Studio when ledger has no holdings/events yet
  if (data.holdings_count === 0 && data.recent_events.length === 0) {
    return (
      <div className="space-y-6 max-w-4xl">
        <div className="cv-card p-6 sm:p-8 space-y-3">
          <div className="inline-flex items-center px-2.5 py-0.5 rounded-full bg-[var(--cv-accent-soft)] text-[var(--cv-accent)] text-[11px] font-semibold uppercase tracking-wider">
            {data.scope_label} · Getting Started
          </div>
          <h1 className="font-serif-display text-[28px] sm:text-[32px] leading-tight text-[var(--cv-ink)]">
            Welcome to your Chavanni Ledger
          </h1>
          <p className="text-[14px] text-[var(--cv-ink-muted)] max-w-2xl leading-relaxed">
            Your SQLite ledger is initialized and private. Import a CAMS/KFintech CAS PDF or
            Zerodha tradebook, add your first asset manually, or sync free AMFI &amp; NSE feeds to
            begin tracking returns and taxes.
          </p>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          <button
            type="button"
            onClick={() => onNavigate("inbox")}
            className="cv-card p-5 text-left hover:border-[var(--cv-accent)] group space-y-2.5"
          >
            <div className="w-9 h-9 rounded-[8px] bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] flex items-center justify-center">
              <Upload className="w-4 h-4" />
            </div>
            <div className="text-[15px] font-semibold flex items-center justify-between">
              <span>1. Import statements</span>
              <ArrowUpRight className="w-4 h-4 text-[var(--cv-ink-muted)] group-hover:text-[var(--cv-accent)]" />
            </div>
            <p className="text-[12px] text-[var(--cv-ink-muted)] leading-relaxed">
              Drop CAMS/KFintech CAS PDFs, NSDL/CDSL Demat CAS, Zerodha CSV/XLSX, or CDSL Easi
              files with automatic deduplication.
            </p>
          </button>

          <button
            type="button"
            onClick={onOpenManual}
            className="cv-card p-5 text-left hover:border-[var(--cv-accent)] group space-y-2.5"
          >
            <div className="w-9 h-9 rounded-[8px] bg-[var(--cv-accent-soft)] text-[var(--cv-accent)] flex items-center justify-center">
              <Plus className="w-4 h-4" />
            </div>
            <div className="text-[15px] font-semibold flex items-center justify-between">
              <span>2. Add holding manually</span>
              <ArrowUpRight className="w-4 h-4 text-[var(--cv-ink-muted)] group-hover:text-[var(--cv-accent)]" />
            </div>
            <p className="text-[12px] text-[var(--cv-ink-muted)] leading-relaxed">
              Record Indian stocks, mutual funds, SGBs, EPF, or PPF with live NSE &amp; AMFI
              autocomplete.
            </p>
          </button>

          <button
            type="button"
            disabled={syncing}
            onClick={onSyncAll}
            className="cv-card p-5 text-left hover:border-[var(--cv-accent)] group space-y-2.5 disabled:opacity-60"
          >
            <div className="w-9 h-9 rounded-[8px] bg-[var(--cv-gold-soft)] text-[var(--cv-gold)] flex items-center justify-center">
              <RefreshCw className={`w-4 h-4 ${syncing ? "animate-spin" : ""}`} />
            </div>
            <div className="text-[15px] font-semibold flex items-center justify-between">
              <span>{syncing ? "Syncing feeds…" : "3. Sync free feeds"}</span>
              <ArrowUpRight className="w-4 h-4 text-[var(--cv-ink-muted)] group-hover:text-[var(--cv-accent)]" />
            </div>
            <p className="text-[12px] text-[var(--cv-ink-muted)] leading-relaxed">
              Fetch daily AMFI NAVs, NSE UDiFF Bhavcopy closes, and Nifty 50 TRI benchmark data at
              zero cost.
            </p>
          </button>
        </div>
      </div>
    );
  }

  const maxTopWeight = Math.max(1, ...topHoldings.map((h) => Number(h.weight_pct || 0)));

  return (
    <div className="space-y-5">
      {/* Editorial Wealth Hero Band */}
      <section className="cv-card p-5 sm:p-6 space-y-5">
        <div className="flex flex-col lg:flex-row lg:items-start lg:justify-between gap-4">
          <div className="space-y-2 min-w-0">
            <div className="inline-flex items-center gap-2 px-2.5 py-0.5 rounded-full bg-[var(--cv-accent-soft)] text-[var(--cv-accent)] text-[11px] font-semibold uppercase tracking-wider">
              <span>{data.scope_label}</span>
              <span>·</span>
              <span>
                {data.holdings_count} Active Holding{data.holdings_count === 1 ? "" : "s"}
              </span>
            </div>

            <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
              <h1 className="text-[30px] sm:text-[36px] font-semibold tracking-tight leading-none text-[var(--cv-ink)]">
                <Money value={data.net_worth} privacy={privacy} />
              </h1>
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[12px] font-semibold">
                <span className="text-[var(--cv-ink-muted)] font-normal">1D</span>
                <Money
                  value={data.day_change}
                  privacy={privacy}
                  signed
                  showArrow
                  pct={data.day_change_pct}
                />
              </span>
            </div>
            {data.holdings_count > 0 && (
              <div className="text-[11.5px] text-[var(--cv-ink-muted)]">
                Day change covers {data.day_change_holdings_count} of {data.holdings_count} holding
                {data.holdings_count === 1 ? "" : "s"}
                {dayChangeDates.length > 0 &&
                  ` · prices as of ${dayChangeDates.map((d) => formatDayMonth(d)).join(", ")}`}
              </div>
            )}

            <p className="font-serif-lead text-[17px] sm:text-[19px] text-[var(--cv-ink-muted)] max-w-[72ch]">
              {privacy ? maskInrText(data.lead_sentence) : data.lead_sentence}
            </p>
            {data.pending_bonus_note && (
              <p className="text-[11.5px] text-[var(--cv-warning)] leading-snug">{data.pending_bonus_note}</p>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={() => onNavigate("inbox")}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-[6px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] text-[13px] font-semibold transition-colors"
            >
              <Upload className="w-3.5 h-3.5" />
              <span>Import Statements</span>
            </button>
            <button
              type="button"
              disabled={syncing}
              onClick={onSyncAll}
              className="inline-flex items-center gap-1.5 px-3 py-2 rounded-[6px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] text-[13px] font-semibold hover:border-[var(--cv-accent)] disabled:opacity-60 transition-colors"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${syncing ? "animate-spin" : ""}`} />
              <span>{syncing ? "Syncing…" : "Sync Free Feeds"}</span>
            </button>
          </div>
        </div>

        {/* Unified 4-Metric Architectural Strip */}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 divide-y sm:divide-y-0 sm:divide-x divide-[var(--cv-rule)] border-t border-[var(--cv-rule)] pt-4">
          <div className="pb-3 sm:pb-0 sm:pr-4 space-y-1">
            <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
              Invested Capital
            </div>
            <div className="text-[19px] font-semibold text-[var(--cv-ink)]">
              <Money value={data.total_invested} privacy={privacy} />
            </div>
            <div className="text-[12px] text-[var(--cv-ink-muted)] space-y-0.5">
              {data.cost_unknown_count > 0 ? (
                <div className="text-[var(--cv-warning)]">
                  Leaves out {data.cost_unknown_count} holding{data.cost_unknown_count === 1 ? "" : "s"} with
                  unknown cost (<Money value={data.cost_unknown_value} privacy={privacy} compact /> value)
                </div>
              ) : data.unpriced_count === 0 ? (
                <div>Cost basis across active lots</div>
              ) : null}
              {data.unpriced_count > 0 && (
                <div className="text-[var(--cv-warning)]">
                  Leaves out {data.unpriced_count} holding{data.unpriced_count === 1 ? "" : "s"} with no
                  price
                </div>
              )}
            </div>
          </div>

          <div className="py-3 sm:py-0 sm:px-4 space-y-1">
            <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
              Unrealized P&amp;L
            </div>
            <div className="text-[19px] font-semibold">
              <Money
                value={data.total_gain}
                privacy={privacy}
                signed
                showArrow
                pct={data.total_gain_pct}
              />
            </div>
            <div className="text-[12px] text-[var(--cv-ink-muted)] space-y-0.5">
              {data.cost_unknown_count > 0 && (
                <div className="text-[var(--cv-warning)]">
                  Leaves out {data.cost_unknown_count} holding
                  {data.cost_unknown_count === 1 ? "" : "s"} with unknown cost (
                  <Money value={data.cost_unknown_value} privacy={privacy} compact /> value)
                </div>
              )}
              {data.unpriced_count > 0 && (
                <div className="text-[var(--cv-warning)]">
                  Leaves out {data.unpriced_count} holding{data.unpriced_count === 1 ? "" : "s"} with no
                  price
                </div>
              )}
              {Number(data.bonus_stripping_adjustment ?? "0") > 0 && (
                <div title="Ignored bonus-stripping losses are added to tax cost; invested stays what was paid.">
                  Includes bonus-stripping tax adjustment of{" "}
                  <Money value={data.bonus_stripping_adjustment} privacy={privacy} compact />
                </div>
              )}
              {data.cost_unknown_count === 0 && data.unpriced_count === 0 && (
                <div>Mark-to-market above cost</div>
              )}
            </div>
          </div>

          <div className="py-3 sm:py-0 sm:px-4 space-y-1">
            <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)] flex items-center gap-1">
              <span>Portfolio TWR</span>
              <InfoTip term="TWR" />
            </div>
            <div className="pt-0.5">
              <ReturnBadge kind="TWR" ratePct={data.twr_pct} annualised={data.twr_annualised} />
            </div>
            <div className="text-[12px] text-[var(--cv-ink-muted)]">
              {data.benchmark_twr_pct !== null ? (
                <span className="inline-flex flex-wrap items-center gap-1.5">
                  <span>
                    Nifty 50: {Number(data.benchmark_twr_pct) >= 0 ? "+" : "−"}
                    {Math.abs(Number(data.benchmark_twr_pct)).toFixed(1)}%
                    {data.twr_annualised ? " p.a." : ""}
                  </span>
                  {benchmarkDiffPp !== null && (
                    <span
                      className={`font-semibold ${
                        benchmarkDiffPp >= 0 ? "text-[var(--cv-gain)]" : "text-[var(--cv-loss)]"
                      }`}
                    >
                      vs Nifty 50: {benchmarkDiffPp >= 0 ? "+" : "−"}
                      {Math.abs(benchmarkDiffPp).toFixed(1)} pp
                    </span>
                  )}
                </span>
              ) : (
                <span>
                  {data.twr_pct === null
                    ? "No return in this period to compare with Nifty 50"
                    : "Sync feeds for Nifty 50 TRI"}
                </span>
              )}
            </div>
            {data.twr_excluded_count > 0 && (
              <div className="text-[12px] text-[var(--cv-warning)]">
                Leaves out {data.twr_excluded_count} instrument{data.twr_excluded_count === 1 ? "" : "s"}:{" "}
                {(data.returns_left_out ?? [])
                  .filter((r) => r.twr)
                  .map((r) => `${r.count} where ${r.label}`)
                  .join("; ")}
              </div>
            )}
          </div>

          <div className="pt-3 sm:pt-0 sm:pl-4 space-y-1">
            <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)] flex items-center gap-1">
              <span>Your Money (XIRR)</span>
              <InfoTip term="XIRR" />
            </div>
            <div className="pt-0.5">
              <ReturnBadge kind="XIRR" ratePct={data.xirr_pct} annualised={data.xirr_annualised} />
            </div>
            <div className="text-[12px] text-[var(--cv-ink-muted)]">
              {data.xirr_multi_root_warning ? "Multi-root cashflows flagged" : "Money-weighted"}
            </div>
            {data.xirr_excluded_count > 0 && (
              <div className="text-[12px] text-[var(--cv-warning)]">
                Leaves out {data.xirr_excluded_count} instrument{data.xirr_excluded_count === 1 ? "" : "s"}:{" "}
                {(data.returns_left_out ?? []).map((r) => `${r.count} where ${r.label}`).join("; ")}
              </div>
            )}
          </div>
        </div>
      </section>

      {/* Smart Freshness Bar */}
      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setFreshnessExpanded((v) => !v)}
            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)] text-[12px] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
          >
            <CheckCircle2 className="w-3.5 h-3.5 text-[var(--cv-gain)]" />
            <span>
              {staleChips.length === 0
                ? `All ${data.freshness_chips.length} data sources fresh`
                : `${freshCount} of ${data.freshness_chips.length} sources fresh`}
            </span>
            {freshnessExpanded ? (
              <ChevronUp className="w-3.5 h-3.5" />
            ) : (
              <ChevronDown className="w-3.5 h-3.5" />
            )}
          </button>

          {staleChips.map((chip) => (
            <button
              key={chip.source_kind}
              type="button"
              onClick={() =>
                onNavigate("inbox", {
                  inboxTab: chip.source_kind.startsWith("sync-") ? "jobs" : "upload",
                })
              }
              className="inline-flex items-center gap-1.5 text-left px-2.5 py-1 rounded-[6px] border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] text-[12px] font-semibold hover:border-[var(--cv-warning)]"
            >
              <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
              <span>
                {chip.source_kind.startsWith("sync-")
                  ? `${chip.label} · ${pricesAsOfLabel(chip.last_date)} · ${lastCheckedLabel(chip.last_checked_at)}`
                  : `${chip.label} · ${chip.age_days !== null ? `${chip.age_days}d old` : "never"}`}{" "}
                · Update →
              </span>
            </button>
          ))}
        </div>

        {freshnessExpanded && (
          <div className="flex flex-wrap items-center gap-2 p-2.5 rounded-[8px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]">
            {data.freshness_chips.map((chip) => (
              <button
                key={chip.source_kind}
                type="button"
                onClick={() =>
                  onNavigate("inbox", {
                    inboxTab: chip.source_kind.startsWith("sync-") ? "jobs" : "upload",
                  })
                }
                className={`inline-flex items-center gap-1.5 text-left px-2.5 py-1 rounded-[5px] border text-[12px] ${
                  chip.stale
                    ? "border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] font-semibold"
                    : "border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
                }`}
              >
                {chip.stale ? (
                  <AlertTriangle className="w-3 h-3" />
                ) : (
                  <CheckCircle2 className="w-3 h-3 text-[var(--cv-gain)]" />
                )}
                <span>
                  {chip.source_kind.startsWith("sync-")
                    ? `${chip.label} · ${pricesAsOfLabel(chip.last_date)} · ${lastCheckedLabel(chip.last_checked_at)}`
                    : `${chip.label} · ${chip.age_days !== null ? `${chip.age_days} d` : "never"}`}
                </span>
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Main Content + 296px Right Editorial Margin Notes */}
      <div className="grid grid-cols-1 xl:grid-cols-[minmax(0,1fr)_296px] gap-6 items-start">
        <div className="space-y-5 min-w-0">
          {/* Hero Performance / Wealth Growth Chart with Integrated Period Switcher */}
          <LedgerChart
            title={
              perfMode === "twr"
                ? "Time-Weighted Return vs Nifty 50 TRI"
                : "Portfolio Growth vs Net Invested"
            }
            subtitle={`Period: ${selectedPeriod} · Daily mark-to-market replay`}
            ariaSummary="Chart comparing portfolio performance against Nifty 50 TRI and invested capital."
            height={265}
            themeKey={`${themeKey}-${perfMode}-${privacy}-${selectedPeriod}`}
            buildOption={heroChartOption}
            headerExtra={
              <div className="flex flex-wrap items-center gap-2">
                <div
                  className="inline-flex items-center border border-[var(--cv-rule)] rounded-[6px] bg-[var(--cv-surface)] p-0.5 text-[11px]"
                  role="group"
                  aria-label="Chart period"
                >
                  {PERIODS.map((p) => (
                    <button
                      key={p}
                      type="button"
                      aria-pressed={selectedPeriod === p}
                      onClick={() => onSelectPeriod(p)}
                      className={`px-2 py-0.5 rounded-[4px] transition-colors ${
                        selectedPeriod === p
                          ? "bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold"
                          : "text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
                      }`}
                    >
                      {p}
                    </button>
                  ))}
                </div>

                <div className="inline-flex items-center border border-[var(--cv-rule)] rounded-[6px] bg-[var(--cv-surface)] p-0.5 text-[11px]">
                  <button
                    type="button"
                    aria-pressed={perfMode === "twr"}
                    onClick={() => setPerfMode("twr")}
                    className={`px-2 py-0.5 rounded-[4px] ${
                      perfMode === "twr"
                        ? "bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold"
                        : "text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
                    }`}
                  >
                    Returns vs Nifty 50
                  </button>
                  <button
                    type="button"
                    aria-pressed={perfMode === "wealth"}
                    onClick={() => setPerfMode("wealth")}
                    className={`px-2 py-0.5 rounded-[4px] ${
                      perfMode === "wealth"
                        ? "bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold"
                        : "text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
                    }`}
                  >
                    Wealth Growth (₹)
                  </button>
                </div>
              </div>
            }
            tableHeaders={["Date", "Portfolio Value (₹)", "Invested (₹)", "TWR %", "Nifty 50 %"]}
            tableRows={series.map((p) => [
              p.as_of,
              privacy ? "₹ •••••" : Number(p.portfolio_value).toLocaleString("en-IN"),
              privacy ? "₹ •••••" : Number(p.invested).toLocaleString("en-IN"),
              p.twr_pct !== null ? `${p.twr_pct}%` : "—",
              p.benchmark_pct !== null ? `${p.benchmark_pct}%` : "—",
            ])}
          />

          {/* 2-Col Visual Allocation Bento: Asset Mix + Market Cap / Sectors */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            {/* Asset Mix with Center Callout & Full Tabular Legend */}
            <section className="cv-card p-4 flex flex-col justify-between">
              <div className="flex items-center justify-between gap-2 mb-3">
                <div>
                  <h3 className="text-[13px] font-semibold tracking-tight">Asset Mix</h3>
                  <p className="text-[11px] text-[var(--cv-ink-muted)]">
                    Across {assetMix.length} asset {assetMix.length === 1 ? "class" : "classes"}
                  </p>
                </div>
                <button
                  type="button"
                  aria-pressed={assetShowTable}
                  onClick={() => setAssetShowTable((v) => !v)}
                  className="text-[11px] font-semibold px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
                >
                  {assetShowTable ? `Chart (${assetMix.length})` : "Show as table"}
                </button>
              </div>

              {assetShowTable ? (
                <div className="overflow-auto max-h-[240px] border border-[var(--cv-rule)] rounded-[6px]">
                  <table className="cv-ledger-table cv-ledger-table-compact">
                    <thead>
                      <tr>
                        <th>Category</th>
                        <th className="num">Value</th>
                        <th className="num">Share</th>
                      </tr>
                    </thead>
                    <tbody>
                      {assetMix.map((s) => (
                        <tr key={s.label}>
                          <td className="font-semibold">{s.label}</td>
                          <td className="num">
                            <Money value={s.value} privacy={privacy} />
                          </td>
                          <td className="num">{s.pct}%</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <div className="grid grid-cols-1 sm:grid-cols-[140px_minmax(0,1fr)] gap-3 items-center my-auto">
                  <div className="relative h-[164px] w-full flex items-center justify-center">
                    <div ref={donutRef} className="w-full h-full" />
                    <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center text-center px-2">
                      <span className="text-[10px] uppercase tracking-wider text-[var(--cv-ink-muted)] font-semibold">
                        Total
                      </span>
                      <span className="text-[12px] font-semibold text-[var(--cv-ink)]">
                        {data.net_worth !== null ? fmtCompactInr(Number(data.net_worth), privacy) : "—"}
                      </span>
                    </div>
                  </div>
                  <div className="space-y-2 min-w-0">
                    {assetMix.map((s, idx) => (
                      <div key={s.label} className="flex items-center justify-between gap-2 text-[12px] min-w-0">
                        <div className="flex items-center gap-1.5 min-w-0">
                          <span
                            className="w-2 h-2 rounded-full shrink-0"
                            style={{ backgroundColor: assetPalette[idx % assetPalette.length] }}
                          />
                          <span className="truncate text-[var(--cv-ink)]" title={s.label}>
                            {s.label}
                          </span>
                        </div>
                        <div className="flex items-center gap-1.5 shrink-0">
                          <span className="text-[var(--cv-ink-muted)] font-mono-code text-[11px] hidden min-[1520px]:inline">
                            {fmtCompactInr(Number(s.value), privacy)}
                          </span>
                          <span className="font-semibold w-10 text-right">{s.pct}%</span>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </section>

            {/* Market Cap Proportional Strip OR Sector Horizontal Bars */}
            {breakdownMode === "sector" ? (
              <LedgerChart
                title="Top Sector Exposure"
                subtitle="Look-through equity sector breakdown"
                ariaSummary="Equity breakdown by sector."
                height={200}
                themeKey={`${themeKey}-sector-${privacy}`}
                buildOption={sectorBarOption}
                emptyMessage="No equity sector data in this scope yet. Run Sync Free Feeds or MF Monthly Holdings to populate sectors."
                headerExtra={
                  <div className="inline-flex items-center border border-[var(--cv-rule)] rounded-[6px] bg-[var(--cv-surface)] p-0.5 text-[11px]">
                    <button
                      type="button"
                      aria-pressed={false}
                      onClick={() => setBreakdownMode("cap")}
                      className="px-2 py-0.5 rounded-[4px] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
                    >
                      Market Cap
                    </button>
                    <button
                      type="button"
                      aria-pressed={true}
                      onClick={() => setBreakdownMode("sector")}
                      className="px-2 py-0.5 rounded-[4px] bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold"
                    >
                      Top Sectors
                    </button>
                  </div>
                }
                tableHeaders={["Sector", "Value (₹)", "Share"]}
                tableRows={sectorMix.map((s) => [
                  s.label,
                  privacy ? "₹ •••••" : Number(s.value).toLocaleString("en-IN"),
                  `${s.pct}%`,
                ])}
              />
            ) : (
              <section className="cv-card p-4 flex flex-col justify-between">
                <div className="flex flex-wrap items-start justify-between gap-2 mb-3">
                  <div>
                    <h3 className="text-[13px] font-semibold tracking-tight">
                      Equity Market Cap Mix
                    </h3>
                    <p className="text-[11px] text-[var(--cv-ink-muted)]">
                      Direct stocks &amp; equity funds
                    </p>
                  </div>
                  <div className="flex items-center gap-2">
                    <div className="inline-flex items-center border border-[var(--cv-rule)] rounded-[6px] bg-[var(--cv-surface)] p-0.5 text-[11px]">
                      <button
                        type="button"
                        aria-pressed={true}
                        onClick={() => setBreakdownMode("cap")}
                        className="px-2 py-0.5 rounded-[4px] bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold"
                      >
                        Market Cap
                      </button>
                      <button
                        type="button"
                        aria-pressed={false}
                        onClick={() => setBreakdownMode("sector")}
                        className="px-2 py-0.5 rounded-[4px] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
                      >
                        Top Sectors
                      </button>
                    </div>
                    <button
                      type="button"
                      aria-pressed={capShowTable}
                      onClick={() => setCapShowTable((v) => !v)}
                      className="text-[11px] font-semibold px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
                    >
                      {capShowTable ? `Visual (${capMix.length})` : "Show as table"}
                    </button>
                  </div>
                </div>

                {capShowTable ? (
                  <div className="overflow-auto max-h-[220px] border border-[var(--cv-rule)] rounded-[6px]">
                    <table className="cv-ledger-table cv-ledger-table-compact">
                      <thead>
                        <tr>
                          <th>Market Cap</th>
                          <th className="num">Value</th>
                          <th className="num">Share</th>
                        </tr>
                      </thead>
                      <tbody>
                        {capMix.map((s) => (
                          <tr key={s.label}>
                            <td className="font-semibold">{s.label}</td>
                            <td className="num">
                              <Money value={s.value} privacy={privacy} />
                            </td>
                            <td className="num">{s.pct}%</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : capMix.length === 0 ? (
                  <div className="py-10 text-center text-[12px] text-[var(--cv-ink-muted)]">
                    No equity market-cap data in this scope.
                  </div>
                ) : (
                  <div className="space-y-4 my-auto">
                    {/* Proportional Stacked Bar */}
                    <div className="h-4 w-full rounded-full overflow-hidden flex bg-[var(--cv-surface-sunken)] border border-[var(--cv-rule)]">
                      {capMix.map((s, idx) => (
                        <div
                          key={s.label}
                          title={`${s.label}: ${s.pct}%`}
                          style={{
                            width: `${Math.max(2, Number(s.pct))}%`,
                            backgroundColor: assetPalette[idx % assetPalette.length],
                          }}
                          className="h-full border-r border-[var(--cv-surface-raised)] last:border-r-0"
                        />
                      ))}
                    </div>

                    <div className="divide-y divide-[var(--cv-rule)]">
                      {capMix.map((s, idx) => (
                        <div
                          key={s.label}
                          className="py-2 flex items-center justify-between gap-2 text-[13px]"
                        >
                          <div className="flex items-center gap-2">
                            <span
                              className="w-2.5 h-2.5 rounded-full shrink-0"
                              style={{ backgroundColor: assetPalette[idx % assetPalette.length] }}
                            />
                            <span className="font-semibold">{s.label}</span>
                          </div>
                          <div className="flex items-center gap-3">
                            <span className="text-[12px] text-[var(--cv-ink-muted)] font-mono-code">
                              {fmtCompactInr(Number(s.value), privacy)}
                            </span>
                            <span className="font-semibold w-12 text-right">{s.pct}%</span>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </section>
            )}
          </div>

          {/* 2-Col Interactive Top Holdings & 12M Investment Pace */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <section className="cv-card p-4 flex flex-col justify-between">
              <div className="flex items-center justify-between gap-2 mb-3">
                <div>
                  <h3 className="text-[13px] font-semibold tracking-tight">
                    Top Holdings by Weight
                  </h3>
                  <p className="text-[11px] text-[var(--cv-ink-muted)]">
                    Click any row to inspect lots &amp; transactions
                  </p>
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => onNavigate("holdings")}
                    className="text-[11px] font-semibold text-[var(--cv-accent)] hover:underline"
                  >
                    All →
                  </button>
                  <button
                    type="button"
                    aria-pressed={topHoldingsShowTable}
                    onClick={() => setTopHoldingsShowTable((v) => !v)}
                    className="text-[11px] font-semibold px-2 py-0.5 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
                  >
                    {topHoldingsShowTable ? "Bars" : "Table"}
                  </button>
                </div>
              </div>

              {topHoldingsShowTable ? (
                <div className="overflow-auto max-h-[240px] border border-[var(--cv-rule)] rounded-[6px]">
                  <table className="cv-ledger-table cv-ledger-table-compact">
                    <thead>
                      <tr>
                        <th>Holding</th>
                        <th className="num">Weight</th>
                        <th className="num">Value</th>
                        <th className="num">P&amp;L %</th>
                      </tr>
                    </thead>
                    <tbody>
                      {topHoldings.map((h) => (
                        <tr
                          key={h.instrument_id}
                          onClick={() =>
                            onNavigate("holdings", { instrumentId: h.instrument_id })
                          }
                          className="cursor-pointer"
                        >
                          <td className="font-semibold max-w-[180px]">
                            <div className="truncate">{h.name}</div>
                            {h.pending_bonus_note && (
                              <div className="text-[10px] font-normal text-[var(--cv-warning)] whitespace-normal leading-snug">
                                {h.pending_bonus_note}
                              </div>
                            )}
                          </td>
                          <td className="num">{h.weight_pct}%</td>
                          <td className="num">
                            <Money value={h.market_value} privacy={privacy} />
                          </td>
                          <td className="num">
                            {h.unrealized_gain_pct !== null ? `${h.unrealized_gain_pct}%` : "—"}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <div className="space-y-2">
                  {topHoldings.map((h) => {
                    const barPct = Math.min(
                      100,
                      (Number(h.weight_pct || 0) / maxTopWeight) * 100
                    );
                    const gainNum =
                      h.unrealized_gain_pct !== null ? Number(h.unrealized_gain_pct) : null;
                    return (
                      <button
                        key={h.instrument_id}
                        type="button"
                        onClick={() => onNavigate("holdings", { instrumentId: h.instrument_id })}
                        className="w-full text-left p-1.5 -mx-1.5 rounded-[6px] hover:bg-[var(--cv-surface-sunken)] transition-colors space-y-1"
                      >
                        <div className="flex items-center justify-between gap-2 text-[12px]">
                          <span className="font-semibold truncate text-[var(--cv-ink)]">
                            {h.name}
                          </span>
                          <div className="flex items-center gap-2 shrink-0">
                            <span className="text-[11px] text-[var(--cv-ink-muted)]">
                              <Money value={h.market_value} privacy={privacy} compact />
                            </span>
                            <span className="font-semibold w-11 text-right">{h.weight_pct}%</span>
                          </div>
                        </div>
                        {h.pending_bonus_note && (
                          <div className="text-[10px] text-[var(--cv-warning)] leading-snug">
                            {h.pending_bonus_note}
                          </div>
                        )}
                        <div className="flex items-center gap-2">
                          <div className="flex-1 h-1.5 rounded-full bg-[var(--cv-surface-sunken)] overflow-hidden">
                            <div
                              className="h-full rounded-full bg-[var(--cv-accent)]"
                              style={{ width: `${barPct}%` }}
                            />
                          </div>
                          {gainNum !== null && (
                            <span
                              className={`text-[10px] font-semibold w-12 text-right ${
                                gainNum >= 0 ? "text-[var(--cv-gain)]" : "text-[var(--cv-loss)]"
                              }`}
                            >
                              {gainNum >= 0 ? "+" : "−"}
                              {Math.abs(gainNum).toFixed(1)}%
                            </span>
                          )}
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
            </section>

            <LedgerChart
              title="Monthly Cashflows (Last 12M)"
              subtitle={`Net 12M flow: ${fmtCompactInr(net12mInflow, privacy)}`}
              ariaSummary="Bar chart of monthly inflows and outflows over the past 12 months."
              height={236}
              themeKey={`${themeKey}-cf-${privacy}`}
              buildOption={monthlyCashflowOption}
              tableHeaders={["Month", "Inflows (₹)", "Outflows (₹)", "Net (₹)"]}
              tableRows={monthlyCfs.map((m) => [
                m.label,
                privacy ? "₹ •••••" : Number(m.inflow).toLocaleString("en-IN"),
                privacy ? "₹ •••••" : Number(m.outflow).toLocaleString("en-IN"),
                privacy ? "₹ •••••" : Number(m.net).toLocaleString("en-IN"),
              ])}
            />
          </div>

          {/* Top Gainers & Losers / Portfolio Health */}
          {(topGainers.length > 0 || topLosers.length > 0) && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div className="cv-card p-4 space-y-2.5">
                <div className="flex items-center justify-between">
                  <h3 className="text-[13px] font-semibold flex items-center gap-1.5">
                    <TrendingUp className="w-4 h-4 text-[var(--cv-gain)]" />
                    <span>Top Gainers</span>
                  </h3>
                  <button
                    type="button"
                    onClick={() => onNavigate("holdings")}
                    className="text-[11px] font-semibold text-[var(--cv-accent)] hover:underline"
                  >
                    All holdings →
                  </button>
                </div>
                {topGainers.length === 0 ? (
                  <p className="text-[12px] text-[var(--cv-ink-muted)] py-2">
                    No priced holdings with gains yet.
                  </p>
                ) : (
                  <div className="divide-y divide-[var(--cv-rule)]">
                    {topGainers.map((h) => (
                      <button
                        key={h.instrument_id}
                        type="button"
                        onClick={() => onNavigate("holdings", { instrumentId: h.instrument_id })}
                        className="w-full py-2 flex items-center justify-between gap-2 text-left hover:bg-[var(--cv-surface-sunken)] rounded-[5px] px-1.5 -mx-1.5 transition-colors"
                      >
                        <div className="min-w-0">
                          <div className="text-[12.5px] font-semibold truncate">{h.name}</div>
                          <div className="text-[11px] text-[var(--cv-ink-muted)]">
                            <Money value={h.market_value} privacy={privacy} /> · {h.weight_pct}%
                          </div>
                        </div>
                        <div className="text-right shrink-0 text-[12px] font-semibold">
                          <Money
                            value={h.unrealized_gain}
                            privacy={privacy}
                            signed
                            showArrow
                            pct={h.unrealized_gain_pct}
                          />
                        </div>
                      </button>
                    ))}
                  </div>
                )}
              </div>

              {topLosers.length > 0 ? (
                <div className="cv-card p-4 space-y-2.5">
                  <div className="flex items-center justify-between">
                    <h3 className="text-[13px] font-semibold flex items-center gap-1.5">
                      <TrendingDown className="w-4 h-4 text-[var(--cv-loss)]" />
                      <span>Losers / Laggards</span>
                    </h3>
                    <button
                      type="button"
                      onClick={() => onNavigate("tax")}
                      className="text-[11px] font-semibold text-[var(--cv-accent)] hover:underline"
                    >
                      Tax harvesting →
                    </button>
                  </div>
                  <div className="divide-y divide-[var(--cv-rule)]">
                    {topLosers.map((h) => (
                      <button
                        key={h.instrument_id}
                        type="button"
                        onClick={() => onNavigate("holdings", { instrumentId: h.instrument_id })}
                        className="w-full py-2 flex items-center justify-between gap-2 text-left hover:bg-[var(--cv-surface-sunken)] rounded-[5px] px-1.5 -mx-1.5 transition-colors"
                      >
                        <div className="min-w-0">
                          <div className="text-[12.5px] font-semibold truncate">{h.name}</div>
                          <div className="text-[11px] text-[var(--cv-ink-muted)]">
                            <Money value={h.market_value} privacy={privacy} /> · {h.weight_pct}%
                          </div>
                        </div>
                        <div className="text-right shrink-0 text-[12px] font-semibold">
                          <Money
                            value={h.unrealized_gain}
                            privacy={privacy}
                            signed
                            showArrow
                            pct={h.unrealized_gain_pct}
                          />
                        </div>
                      </button>
                    ))}
                  </div>
                </div>
              ) : (
                <div className="cv-card p-4 flex flex-col justify-between space-y-3 bg-[var(--cv-gain-soft)]/35">
                  <div className="space-y-1.5">
                    <div className="flex items-center gap-2 text-[13px] font-semibold text-[var(--cv-gain)]">
                      <ShieldCheck className="w-4 h-4" />
                      <span>Portfolio Health · All holdings in profit</span>
                    </div>
                    <p className="text-[12px] text-[var(--cv-ink-muted)] leading-relaxed">
                      {data.cost_unknown_count > 0 || data.unpriced_count > 0
                        ? `Every priced position with a known cost in ${data.scope_label} currently trades above its FIFO cost basis. Holdings with unknown cost or no price are not included.`
                        : `Every priced position in ${data.scope_label} currently trades above its FIFO cost basis.`}{" "}
                      Check LTCG exemption harvesting headroom or inspect look-through overlap.
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      onClick={() => onNavigate("tax")}
                      className="px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] text-[12px] font-semibold hover:border-[var(--cv-accent)]"
                    >
                      Tax harvesting →
                    </button>
                    <button
                      type="button"
                      onClick={() => onNavigate("overlap")}
                      className="px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] text-[12px] font-semibold hover:border-[var(--cv-accent)]"
                    >
                      Overlap &amp; risk →
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* Asset Allocation Ledger Table */}
          <section className="space-y-2">
            <h2 className="text-[15px] font-semibold tracking-tight">Asset allocation summary</h2>
            <div className="cv-card overflow-x-auto">
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    <th>Bucket</th>
                    <th className="num">Invested</th>
                    <th className="num">Current value</th>
                    <th className="num">Weight</th>
                    <th className="num">Unrealized gain</th>
                  </tr>
                </thead>
                <tbody>
                  {data.allocation_rows.map((row, idx) => (
                    <tr key={row.label}>
                      <td className="font-semibold">
                        <span className="inline-flex items-center gap-2">
                          <span
                            className="w-2 h-2 rounded-full shrink-0"
                            style={{ backgroundColor: assetPalette[idx % assetPalette.length] }}
                          />
                          <span>{row.label}</span>
                        </span>
                      </td>
                      <td className="num">
                        {row.cost_basis === null ? (
                          (row.cost_unknown_count ?? 0) === 0 && (row.unpriced_count ?? 0) > 0 ? (
                            <span className="text-[11px] text-[var(--cv-ink-muted)]">—</span>
                          ) : (
                            <span className="text-[11px] text-[var(--cv-warning)]">Cost unknown</span>
                          )
                        ) : (
                          <Money value={row.cost_basis} privacy={privacy} />
                        )}
                        {row.cost_basis !== null && (row.cost_unknown_count ?? 0) > 0 && (
                          <div className="text-[11px] text-[var(--cv-warning)]">
                            + {row.cost_unknown_count} with unknown cost
                          </div>
                        )}
                        {(row.unpriced_count ?? 0) > 0 && (
                          <div className="text-[11px] text-[var(--cv-warning)]">
                            + {row.unpriced_count} with no price
                          </div>
                        )}
                      </td>
                      <td className="num font-semibold">
                        <Money value={row.market_value} privacy={privacy} />
                      </td>
                      <td className="num">{row.pct !== null ? `${row.pct}%` : "—"}</td>
                      <td className="num">
                        <Money
                          value={row.unrealized_gain}
                          privacy={privacy}
                          signed
                          showArrow
                          pct={row.unrealized_gain_pct}
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
                <tfoot>
                  <tr>
                    <td>Total</td>
                    <td className="num">
                      <Money value={data.total_invested} privacy={privacy} />
                    </td>
                    <td className="num">
                      <Money value={data.net_worth} privacy={privacy} />
                    </td>
                    <td className="num">{Number(data.net_worth ?? 0) > 0 ? "100.0%" : "—"}</td>
                    <td className="num">
                      <Money
                        value={data.total_gain}
                        privacy={privacy}
                        signed
                        showArrow
                        pct={data.total_gain_pct}
                      />
                    </td>
                  </tr>
                  {Number(data.bonus_stripping_adjustment ?? "0") > 0 && (
                    <tr>
                      <td colSpan={5} className="text-[11.5px] font-normal text-[var(--cv-ink-muted)]">
                        Unrealized gain includes a bonus-stripping tax adjustment of{" "}
                        <Money value={data.bonus_stripping_adjustment} privacy={privacy} /> added to
                        bonus units' cost; invested stays what was paid.
                      </td>
                    </tr>
                  )}
                  {data.cost_unknown_count > 0 && (
                    <tr>
                      <td colSpan={5} className="text-[11.5px] font-normal text-[var(--cv-warning)]">
                        Invested and unrealized gain leave out {data.cost_unknown_count} holding
                        {data.cost_unknown_count === 1 ? "" : "s"} with unknown cost (
                        <Money value={data.cost_unknown_value} privacy={privacy} /> value); current
                        value includes {data.cost_unknown_count === 1 ? "it" : "them"}.
                      </td>
                    </tr>
                  )}
                  {data.unpriced_count > 0 && (
                    <tr>
                      <td colSpan={5} className="text-[11.5px] font-normal text-[var(--cv-warning)]">
                        Invested and unrealized gain leave out {data.unpriced_count} holding
                        {data.unpriced_count === 1 ? "" : "s"} with no price; current value and day
                        change also leave {data.unpriced_count === 1 ? "it" : "them"} out.
                      </td>
                    </tr>
                  )}
                </tfoot>
              </table>
            </div>
          </section>

          {/* Recent Ledger Activity */}
          <section className="space-y-2">
            <div className="flex items-center justify-between">
              <h2 className="text-[15px] font-semibold tracking-tight">Recent activity</h2>
              <button
                type="button"
                onClick={() => onNavigate("holdings")}
                className="text-[12px] font-semibold text-[var(--cv-accent)] hover:underline"
              >
                Open full ledger →
              </button>
            </div>
            <div className="cv-card overflow-x-auto">
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    <th>Date</th>
                    <th>Type</th>
                    <th>Instrument</th>
                    <th>Account</th>
                    <th className="num">Units</th>
                    <th className="num">Amount</th>
                  </tr>
                </thead>
                <tbody>
                  {data.recent_events.map((ev) => (
                    <tr
                      key={ev.id}
                      onClick={() => onNavigate("holdings", { instrumentId: ev.instrument_id })}
                      className="cursor-pointer"
                    >
                      <td className="font-mono-code text-[12px] whitespace-nowrap">
                        {ev.trade_date}
                      </td>
                      <td>
                        <span
                          className={`px-1.5 py-0.5 text-[10px] font-semibold rounded-[4px] border whitespace-nowrap ${eventTypePillClass(
                            ev.event_type
                          )}`}
                        >
                          {ev.event_type}
                        </span>
                      </td>
                      <td className="font-semibold max-w-[240px] truncate">{ev.instrument_name}</td>
                      <td className="text-[var(--cv-ink-muted)] text-[12px] whitespace-nowrap">
                        {ev.account_label}
                      </td>
                      <td className="num">{Number(ev.quantity).toFixed(3)}</td>
                      <td className="num">
                        <Money value={ev.amount} privacy={privacy} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </div>

        {/* 296px Right Editorial Margin Risk & Tax Notes */}
        <aside className="space-y-3 xl:sticky xl:top-[68px]">
          <div className="flex items-center justify-between">
            <h2 className="text-[11px] font-semibold text-[var(--cv-ink-muted)] uppercase tracking-[0.08em]">
              Margin Notes
            </h2>
            <span className="px-1.5 py-0.5 rounded-full bg-[var(--cv-surface-sunken)] text-[11px] font-semibold text-[var(--cv-ink-muted)]">
              {data.risk_notes.length}
            </span>
          </div>

          {data.risk_notes.length === 0 ? (
            <div className="cv-card p-4 text-[12.5px] text-[var(--cv-ink-muted)]">
              No active risk or tax alerts in this scope.
            </div>
          ) : (
            data.risk_notes.map((note) => (
              <div
                key={note.note_key}
                className={`cv-card p-3.5 space-y-2 border-l-[3px] ${
                  note.severity === "warning"
                    ? "border-l-[var(--cv-warning)]"
                    : "border-l-[var(--cv-accent)]"
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-start gap-1.5 text-[13px] font-semibold leading-snug">
                    {note.severity === "warning" ? (
                      <AlertTriangle className="w-3.5 h-3.5 text-[var(--cv-warning)] shrink-0 mt-0.5" />
                    ) : (
                      <Info className="w-3.5 h-3.5 text-[var(--cv-accent)] shrink-0 mt-0.5" />
                    )}
                    <span>{note.title}</span>
                  </div>
                  <button
                    type="button"
                    title="Dismiss note"
                    aria-label={`Dismiss ${note.title}`}
                    onClick={() => onDismissNote(note.note_key, "dismiss")}
                    className="text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)] p-0.5 rounded-[4px]"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
                <p className="text-[12px] text-[var(--cv-ink-muted)] leading-relaxed">
                  {privacy ? maskInrText(note.body) : note.body}
                </p>
                <div className="flex items-center justify-between pt-1 border-t border-[var(--cv-rule)]">
                  <button
                    type="button"
                    onClick={() => {
                      if (note.link_path.startsWith("/tax")) {
                        const m = note.link_path.match(/[?&]pan_id=([^&]+)/);
                        onNavigate("tax", { panId: m ? decodeURIComponent(m[1]) : undefined });
                      } else if (note.link_path.startsWith("/reconcile")) {
                        onNavigate("reconcile");
                      } else if (note.link_path.startsWith("/overlap")) {
                        onNavigate("overlap");
                      } else if (note.link_path.startsWith("/inbox")) {
                        onNavigate("inbox");
                      } else {
                        onNavigate("holdings");
                      }
                    }}
                    className="text-[12px] font-semibold text-[var(--cv-accent)] hover:underline"
                  >
                    {note.link_label} →
                  </button>
                  <button
                    type="button"
                    onClick={() => onDismissNote(note.note_key, "snooze")}
                    className="text-[11px] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
                  >
                    Snooze 14d
                  </button>
                </div>
              </div>
            ))
          )}
        </aside>
      </div>
    </div>
  );
};
