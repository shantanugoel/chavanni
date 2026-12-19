import { Upload, RefreshCw } from "lucide-react";
import React from "react";
import type { components } from "../../api/schema";
import { InfoTip } from "../common/InfoTip";
import { QualityBadge } from "../common/QualityBadge";
import { Money, ReturnBadge } from "../money/Money";
import { formatDayMonth } from "../../lib/istDate";
import type { OverviewNavigate } from "../../lib/overview";
import { maskInrText } from "../../lib/privacy";

type OverviewResponse = components["schemas"]["OverviewResponse"];

export const OverviewHero: React.FC<{
  data: OverviewResponse;
  privacy: boolean;
  syncing: boolean;
  sampleMode?: boolean;
  onNavigate: OverviewNavigate;
  onSyncAll: () => void;
}> = ({ data, privacy, syncing, sampleMode = false, onNavigate, onSyncAll }) => {
  const dayChangeDates = data.day_change_dates ?? [];
  const benchmarkDiffPp =
    data.twr_pct !== null && data.benchmark_twr_pct !== null
      ? Number(data.twr_pct) - Number(data.benchmark_twr_pct)
      : null;
  return (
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
              <QualityBadge quality={data.net_worth_quality} subject="Net worth" />
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[12px] font-semibold">
                <span className="text-[var(--cv-ink-muted)] font-normal">1D</span>
                <Money
                  value={data.day_change}
                  privacy={privacy}
                  signed
                  showArrow
                  pct={data.day_change_pct}
                />
                <QualityBadge quality={data.day_change_quality} subject="Day change" compact />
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
              disabled={syncing || sampleMode}
              title={sampleMode ? "Not available with sample data" : undefined}
              onClick={onSyncAll}
              className="inline-flex items-center gap-1.5 px-3 py-2 rounded-[6px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] text-[13px] font-semibold hover:border-[var(--cv-accent)] disabled:opacity-60 transition-colors"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${syncing ? "animate-spin" : ""}`} />
              <span>{syncing ? "Syncing…" : "Sync Free Feeds"}</span>
            </button>
            {sampleMode && (
              <span className="text-[11px] text-[var(--cv-ink-muted)]">
                Feeds are off with sample data
              </span>
            )}
          </div>
        </div>

        {/* Unified 4-Metric Architectural Strip */}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 divide-y sm:divide-y-0 sm:divide-x divide-[var(--cv-rule)] border-t border-[var(--cv-rule)] pt-4">
          <div className="pb-3 sm:pb-0 sm:pr-4 space-y-1">
            <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
              Invested Capital
            </div>
            <div className="text-[17px] min-[1440px]:text-[19px] font-semibold text-[var(--cv-ink)] flex flex-wrap items-center gap-1.5">
              <Money value={data.total_invested} privacy={privacy} />
              <QualityBadge quality={data.invested_quality} subject="Invested capital" compact />
            </div>
            <div className="text-[12px] text-[var(--cv-ink-muted)] flex flex-wrap items-center gap-1.5">
              Cost basis across active lots
            </div>
          </div>

          <div className="py-3 sm:py-0 sm:px-4 space-y-1">
            <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
              Unrealized P&amp;L
            </div>
            <div className="text-[17px] min-[1440px]:text-[19px] font-semibold">
              <Money
                value={data.total_gain}
                privacy={privacy}
                signed
                showArrow
                pct={data.total_gain_pct}
                wrapPct
              />
            </div>
            <div className="text-[12px] text-[var(--cv-ink-muted)] flex flex-wrap items-center gap-1.5">
              <span>Mark-to-market {Number(data.total_gain ?? 0) < 0 ? "below" : "above"} cost</span>
              <QualityBadge quality={data.gain_quality} subject="Unrealized P&L" compact />
              {Number(data.bonus_stripping_adjustment ?? "0") > 0 && (
                <span title="Ignored bonus-stripping losses are added to tax cost; invested stays what was paid.">
                  Includes bonus-stripping tax adjustment of{" "}
                  <Money value={data.bonus_stripping_adjustment} privacy={privacy} compact />
                </span>
              )}
            </div>
          </div>

          <div className="py-3 sm:py-0 sm:px-4 space-y-1">
            <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)] flex items-center gap-1">
              <span>Portfolio TWR</span>
              <InfoTip term="TWR" />
            </div>
            <div className="pt-0.5 flex items-center gap-1.5 flex-wrap">
              <ReturnBadge kind="TWR" ratePct={data.twr_pct} annualised={data.twr_annualised} />
              <QualityBadge quality={data.twr_quality} subject="Portfolio TWR" compact />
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
          </div>

          <div className="pt-3 sm:pt-0 sm:pl-4 space-y-1">
            <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)] flex items-center gap-1">
              <span>Your Money (XIRR)</span>
              <InfoTip term="XIRR" />
            </div>
            <div className="pt-0.5 flex items-center gap-1.5 flex-wrap">
              <ReturnBadge kind="XIRR" ratePct={data.xirr_pct} annualised={data.xirr_annualised} />
              <QualityBadge quality={data.xirr_quality} subject="XIRR" compact />
            </div>
            <div className="text-[12px] text-[var(--cv-ink-muted)]">
              {data.xirr_multi_root_warning ? "Multi-root cashflows flagged" : "Money-weighted"}
            </div>

          </div>
        </div>
      </section>
  );
};
