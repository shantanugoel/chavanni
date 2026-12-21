import React from "react";
import type { components } from "../../api/schema";
import { InfoTip } from "../common/InfoTip";
import { QualityBadge } from "../common/QualityBadge";
import { Money, ReturnBadge } from "../money/Money";
import { formatDayMonth } from "../../lib/istDate";
import { fmtCompactInr, type OverviewNavigate } from "../../lib/overview";
import { maskInrText } from "../../lib/privacy";
import { Button } from "../ui/Button";
import { cx } from "../ui/cx";
import { StatCard } from "../ui/StatCard";
import {
  LineChartIcon,
  PercentIcon,
  RefreshIcon,
  TrendingUpIcon,
  UploadIcon,
  WalletIcon,
} from "../ui/icons";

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
  const holdingWord = data.holdings_count === 1 ? "holding" : "holdings";
  const unknownCostValue =
    data.cost_unknown_value !== null && data.cost_unknown_value !== undefined
      ? fmtCompactInr(Number(data.cost_unknown_value), privacy)
      : null;
  const hasException = data.cost_unknown_count > 0 || data.unpriced_count > 0;

  return (
    <section className="space-y-5">
      <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
        <div className="min-w-0">
          <div className="text-sm text-ink-muted">
            Net worth · {data.scope_label} · {data.holdings_count} {holdingWord}
          </div>

          <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1.5">
            <h1 className="text-3xl font-semibold text-ink sm:text-4xl">
              <Money value={data.net_worth} privacy={privacy} />
            </h1>
            <span className="inline-flex items-baseline gap-1.5 text-sm font-medium">
              <span className="font-normal text-ink-muted">1D</span>
              <Money
                value={data.day_change}
                privacy={privacy}
                signed
                showArrow
                pct={data.day_change_pct}
              />
            </span>
            <QualityBadge quality={data.net_worth_quality} subject="Net worth" compact />
          </div>

          {data.holdings_count > 0 && (
            <div className="mt-1.5 text-xs text-ink-muted">
              {dayChangeDates.length > 0
                ? `Priced at ${dayChangeDates.map((d) => formatDayMonth(d)).join(", ")} · day change covers ${data.day_change_holdings_count} of ${data.holdings_count}`
                : `Day change covers ${data.day_change_holdings_count} of ${data.holdings_count} ${holdingWord}`}
            </div>
          )}

          {hasException && (
            <div className="mt-2 flex flex-wrap items-center gap-x-3 text-xs text-warning">
              {data.cost_unknown_count > 0 && (
                <span>
                  {data.cost_unknown_count} {data.cost_unknown_count === 1 ? "holding" : "holdings"}{" "}
                  missing cost
                  {unknownCostValue ? ` — ${unknownCostValue} left out of gain and XIRR` : ""}.
                </span>
              )}
              {data.unpriced_count > 0 && <span>{data.unpriced_count} without a price.</span>}
              <Button variant="link" onClick={() => onNavigate("holdings")}>
                Add cost →
              </Button>
            </div>
          )}

          {data.pending_bonus_note && (
            <p className="mt-1.5 text-xs leading-snug text-warning">
              {privacy ? maskInrText(data.pending_bonus_note) : data.pending_bonus_note}
            </p>
          )}
        </div>

        <div className="flex shrink-0 flex-wrap items-center gap-2">
          <Button variant="primary" size="md" onClick={() => onNavigate("inbox")}>
            <UploadIcon className="size-3.5" />
            <span>Import statements</span>
          </Button>
          <Button
            size="md"
            disabled={syncing || sampleMode}
            title={sampleMode ? "Not available with sample data" : undefined}
            onClick={onSyncAll}
          >
            <RefreshIcon className={cx("size-3.5", syncing && "animate-spin")} />
            <span>{syncing ? "Syncing…" : "Sync feeds"}</span>
          </Button>
          {sampleMode && (
            <span className="text-2xs text-ink-muted">Feeds are off with sample data</span>
          )}
        </div>
      </div>

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard
          icon={WalletIcon}
          label="Invested Capital"
          value={<Money value={data.total_invested} privacy={privacy} />}
          caption="Cost basis across active lots"
        />
        <StatCard
          icon={TrendingUpIcon}
          label={<span>Unrealized P&amp;L</span>}
          value={
            <Money
              value={data.total_gain}
              privacy={privacy}
              signed
              showArrow
              pct={data.total_gain_pct}
              wrapPct
            />
          }
          caption={
            <>
              {Number(data.total_gain ?? 0) < 0 ? "Below cost" : "Above cost"}
              {Number(data.bonus_stripping_adjustment ?? "0") > 0 && (
                <span title="Ignored bonus-stripping losses are added to tax cost; invested stays what was paid.">
                  {" "}· includes{" "}
                  <Money value={data.bonus_stripping_adjustment} privacy={privacy} compact /> tax
                  adjustment
                </span>
              )}
            </>
          }
        />
        <StatCard
          icon={LineChartIcon}
          label={
            <>
              <span>Portfolio TWR</span>
              <InfoTip term="TWR" />
            </>
          }
          value={<ReturnBadge kind="TWR" ratePct={data.twr_pct} annualised={data.twr_annualised} />}
          caption={
            data.benchmark_twr_pct !== null ? (
              <span>
                Nifty 50: {Number(data.benchmark_twr_pct) >= 0 ? "+" : "−"}
                {Math.abs(Number(data.benchmark_twr_pct)).toFixed(1)}%
                {data.twr_annualised ? " p.a." : ""}
                {benchmarkDiffPp !== null && (
                  <>
                    {" "}·{" "}
                    <span
                      className={cx("font-medium", benchmarkDiffPp >= 0 ? "text-gain" : "text-loss")}
                    >
                      {benchmarkDiffPp >= 0 ? "+" : "−"}
                      {Math.abs(benchmarkDiffPp).toFixed(1)} pp
                    </span>
                  </>
                )}
              </span>
            ) : data.twr_pct === null ? (
              "No return in this period to compare with Nifty 50"
            ) : (
              "Sync feeds for Nifty 50 TRI"
            )
          }
        />
        <StatCard
          icon={PercentIcon}
          label={
            <>
              <span>Your Money (XIRR)</span>
              <InfoTip term="XIRR" />
            </>
          }
          value={
            <ReturnBadge kind="XIRR" ratePct={data.xirr_pct} annualised={data.xirr_annualised} />
          }
          caption={
            data.xirr_multi_root_warning
              ? "Multi-root cashflows flagged"
              : data.xirr_excluded_count > 0
              ? `${data.xirr_excluded_count} of ${data.holdings_count} left out`
              : "Money-weighted"
          }
        />
      </div>
    </section>
  );
};
