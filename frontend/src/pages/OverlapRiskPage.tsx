import React, { useMemo, useState } from "react";
import type { components } from "../api/schema";
import { LedgerChart } from "../charts/LedgerChart";
import { EmptyState } from "../components/common/EmptyState";
import { InfoTip } from "../components/common/InfoTip";
import { QualityBadge } from "../components/common/QualityBadge";
import { Money } from "../components/money/Money";
import { FundLookThroughTable } from "../components/overlap/FundLookThroughTable";
import { OverlapMatrix } from "../components/overlap/OverlapMatrix";
import { PlanAuditTable } from "../components/overlap/PlanAuditTable";
import { UncoveredHoldingsTable } from "../components/overlap/UncoveredHoldingsTable";
import { UnderlyingStocksTable } from "../components/overlap/UnderlyingStocksTable";
import { categoryAxis, chartTooltip, valueAxis } from "../charts/options";
import type { ChartTokens } from "../charts/theme";
import { Badge } from "../components/ui/Badge";
import { Button, ButtonLink } from "../components/ui/Button";
import { Meter } from "../components/ui/Meter";
import { PageHeader } from "../components/ui/PageHeader";
import { StatCard } from "../components/ui/StatCard";
import { AlertIcon, RefreshIcon, UploadIcon } from "../components/ui/icons";

type LookThroughResponse = components["schemas"]["LookThroughResponse"];

export interface OverlapRiskPageProps {
  data: LookThroughResponse;
  privacy: boolean;
  sampleMode?: boolean;
  themeKey: string;
  onRunJob?: (jobName: string) => Promise<void>;
}

export const OverlapRiskPage: React.FC<OverlapRiskPageProps> = ({
  data,
  privacy,
  sampleMode = false,
  themeKey,
  onRunJob,
}) => {
  const [syncingMf, setSyncingMf] = useState(false);
  const [syncError, setSyncError] = useState<string | null>(null);
  const sectorOption = useMemo(
    () => (tokens: ChartTokens) => {
      const top = data.sector_allocation.slice(0, 8).reverse();
      return {
        tooltip: chartTooltip(tokens),
        grid: { left: 138, right: 38, top: 10, bottom: 24 },
        xAxis: valueAxis(tokens, "{value}%"),
        yAxis: categoryAxis(tokens, top.map((s) => s.label)),
        series: [
          {
            type: "bar" as const,
            data: top.map((s) => Number(s.pct)),
            itemStyle: { color: tokens.brand, borderRadius: [0, 4, 4, 0] },
            barMaxWidth: 18,
          },
        ],
      };
    },
    [data.sector_allocation]
  );

  const capOption = useMemo(
    () => (tokens: ChartTokens) => {
      const slices = data.market_cap_allocation.slice().reverse();
      return {
        tooltip: chartTooltip(tokens),
        grid: { left: 110, right: 38, top: 10, bottom: 24 },
        xAxis: valueAxis(tokens, "{value}%"),
        yAxis: categoryAxis(tokens, slices.map((s) => s.label)),
        series: [
          {
            type: "bar" as const,
            data: slices.map((s) => Number(s.pct)),
            itemStyle: { color: tokens.palette[1], borderRadius: [0, 4, 4, 0] },
            barMaxWidth: 20,
          },
        ],
      };
    },
    [data.market_cap_allocation]
  );

  const effNum = data.effective_stocks ? Number(data.effective_stocks) : null;
  const effHealth =
    effNum === null
      ? null
      : effNum < 10
      ? { label: "Concentrated", tone: "warning" as const }
      : effNum <= 20
      ? { label: "Moderate", tone: "neutral" as const }
      : { label: "Diversified", tone: "positive" as const };

  const top10Num =
    data.top_10_concentration_pct !== null ? Number(data.top_10_concentration_pct) : null;
  const feeDragNum = Number(data.estimated_annual_commission_drag || 0);
  const coverageKnown = data.total_value !== null && data.coverage_pct !== null;
  const unpricedUncovered = data.uncovered_holdings.filter((u) => u.value === null).length;
  const mfNoDisclosure = data.uncovered_holdings.filter(
    (u) => u.kind === "mutual_fund" && u.reason_code === "no_disclosure"
  );
  const nothingToLookThrough =
    data.total_value === null &&
    data.funds.length === 0 &&
    data.uncovered_holdings.length === 0 &&
    data.underlying_stocks.length === 0;

  if (nothingToLookThrough) {
    return (
      <div className="space-y-6">
        <PageHeader
        title="Look-through"
        description="Direct shares plus ETF and fund disclosures under SEBI Feb-2026 overlap rules."
      />
        <EmptyState
          title="Nothing to look through yet"
          action={
            <ButtonLink
              href="#inbox"
              variant="primary"
              size="md"
            >
              <UploadIcon className="w-3.5 h-3.5" />
              <span>Import statements</span>
            </ButtonLink>
          }
        >
          <p>
            Once you hold shares, ETFs or mutual funds, this page will show which companies they
            really hold, how much of your portfolio is covered by fund disclosures, the pairwise
            overlap between your funds, sector and market-cap mix, and Regular vs Direct plan fee
            drag.
          </p>
          <p className="mt-2">
            Import a statement or add a holding, then sync fund disclosures from Imports.
          </p>
        </EmptyState>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Look-through"
        description="Direct shares plus ETF and fund disclosures under SEBI Feb-2026 overlap rules."
      />

      {/* Coverage headline: what is in the base, what is covered, what is not */}
      <section className="cv-card p-4 space-y-3" aria-label="Look-through coverage">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1">
            <div className="text-sm font-medium text-ink-muted">
              Look-through coverage
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xl font-semibold">
              {coverageKnown ? (
                <>
                  <span>
                    Covers <Money value={data.covered_value} privacy={privacy} decimals={2} /> of{" "}
                    <Money value={data.total_value} privacy={privacy} decimals={2} /> (
                    {data.coverage_pct}%)
                  </span>
                  <QualityBadge
                    quality={data.coverage_quality}
                    subject="Look-through coverage"
                    compact
                  />
                </>
              ) : (
                <>
                  <span>Coverage unavailable</span>
                  <QualityBadge
                    quality={data.coverage_quality}
                    subject="Look-through coverage"
                    compact
                  />
                </>
              )}
            </div>
          </div>
          <div className="flex flex-wrap gap-x-5 gap-y-1 text-xs">
            <div>
              <span className="text-ink-muted">Covered </span>
              <span className="font-medium">
                <Money
                  value={coverageKnown ? data.covered_value : null}
                  privacy={privacy}
                  decimals={2}
                />
              </span>
            </div>
            <div>
              <span className="text-ink-muted">Not in shares </span>
              <span className="font-medium">
                <Money
                  value={coverageKnown ? data.not_in_shares_value : null}
                  privacy={privacy}
                  decimals={2}
                />
              </span>
            </div>
            <div>
              <span className="text-ink-muted">Uncovered </span>
              <span className="font-medium">
                <Money
                  value={coverageKnown ? data.uncovered_value : null}
                  privacy={privacy}
                  decimals={2}
                />
              </span>
              {unpricedUncovered > 0 && (
                <span className="text-ink-muted">
                  {" "}+ {unpricedUncovered} with no price (value unknown)
                </span>
              )}
            </div>
          </div>
        </div>
        <div className="space-y-1 text-xs text-ink-muted leading-relaxed">
          <p>{data.base_description}</p>
          <p>{data.coverage_description}</p>
          <p>Company percentages below are shares of {data.stock_pct_base}.</p>
        </div>
      </section>

      {/* Headline Metrics */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
        <StatCard
          label="Covered Value"
          value={
            <Money
              value={coverageKnown ? data.covered_value : null}
              privacy={privacy}
              decimals={2}
            />
          }
          caption="Direct shares + fund share rows"
        />
        <StatCard
          label={
            <>
              <span>Effective Stocks (1 / Σw²)</span>
              <InfoTip term="EFFECTIVE_STOCKS" />
            </>
          }
          value={
            <span className="flex flex-wrap items-center gap-2">
              <span>{data.effective_stocks ?? "—"}</span>
              {effHealth && <Badge tone={effHealth.tone}>{effHealth.label}</Badge>}
            </span>
          }
          caption={`${data.underlying_stocks.length} company exposures`}
        />
        <StatCard
          label="Top-10 Concentration"
          value={top10Num !== null ? `${data.top_10_concentration_pct}%` : "—"}
          caption={
            <>
              {top10Num !== null && (
                <div className="my-1.5">
                  <Meter
                    percent={top10Num}
                    color={top10Num >= 75 ? "var(--cv-warning)" : undefined}
                  />
                </div>
              )}
              Of company exposure
            </>
          }
        />
        <StatCard
          label="Regular-plan fee drag / yr"
          value={
            feeDragNum > 0 ? (
              <span className="text-warning">
                <Money value={data.estimated_annual_commission_drag} privacy={privacy} />
              </span>
            ) : (
              <span className="text-gain">₹0 · All Direct ✓</span>
            )
          }
          caption={feeDragNum > 0 ? "Switching to Direct saves this" : "No plan commission drag"}
        />
      </div>

      <UncoveredHoldingsTable data={data} privacy={privacy} />

      {data.funds.length > 0 && <FundLookThroughTable data={data} privacy={privacy} />}

      {/* Sector & Market-Cap Horizontal Bars */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <LedgerChart
          title="Look-through Sector Exposure"
          ariaSummary="Horizontal bar chart of look-through company sector exposure."
          height={235}
          headingLevel={2}
          themeKey={themeKey}
          buildOption={sectorOption}
          tableHeaders={["Sector", "Value (₹)", "Weight %"]}
          tableRows={data.sector_allocation.map((s) => [
            s.label,
            privacy ? "₹ •••••" : Number(s.value).toLocaleString("en-IN"),
            `${s.pct}%`,
          ])}
        />
        <LedgerChart
          title="Market Cap Allocation"
          ariaSummary="Horizontal bar chart of Large, Mid, and Small cap split."
          height={235}
          headingLevel={2}
          themeKey={themeKey}
          buildOption={capOption}
          tableHeaders={["Market Cap", "Value (₹)", "Weight %"]}
          tableRows={data.market_cap_allocation.map((s) => [
            s.label,
            privacy ? "₹ •••••" : Number(s.value).toLocaleString("en-IN"),
            `${s.pct}%`,
          ])}
        />
      </div>

      {/* Empty-disclosures prompt when user holds MFs whose disclosures haven't been synced */}
      {mfNoDisclosure.length > 0 && (
        <div className="cv-card p-4 border-warning/60 bg-warning-soft flex flex-wrap items-center justify-between gap-3">
          <div className="space-y-1 min-w-0">
            <div className="flex items-center gap-2 text-sm font-medium text-warning">
              <AlertIcon className="w-4 h-4 shrink-0" />
              <span>Mutual fund portfolio disclosures not yet synced</span>
            </div>
            <p className="max-w-prose text-xs text-ink leading-relaxed">
              {mfNoDisclosure.length} mutual fund scheme
              {mfNoDisclosure.length === 1 ? "" : "s"}{" "}
              {mfNoDisclosure.length === 1 ? "has" : "have"} no monthly underlying stock disclosure
              yet—so their values are listed as uncovered and not spread over companies.
            </p>
            {syncError && (
              <p className="text-xs text-error font-medium">{syncError}</p>
            )}
          </div>
          {onRunJob && (
            <div className="flex flex-col items-end gap-1 shrink-0">
              <Button
                disabled={syncingMf || sampleMode}
                title={sampleMode ? "Not available with sample data" : undefined}
                onClick={async () => {
                  setSyncError(null);
                  setSyncingMf(true);
                  try {
                    await onRunJob("sync-mf-portfolios");
                  } catch (err) {
                    setSyncError(
                      err instanceof Error ? err.message : "Failed to sync MF portfolio holdings"
                    );
                  } finally {
                    setSyncingMf(false);
                  }
                }}
                variant="primary"
                size="md"
                className="shrink-0"
              >
                <RefreshIcon className={`w-3.5 h-3.5 ${syncingMf ? "animate-spin" : ""}`} />
                <span>{syncingMf ? "Syncing MF Holdings…" : "Sync MF Holdings Now"}</span>
              </Button>
              {sampleMode && (
                <span className="text-2xs text-ink-muted">
                  Not available with sample data
                </span>
              )}
            </div>
          )}
        </div>
      )}

      <OverlapMatrix data={data} />

      <UnderlyingStocksTable data={data} privacy={privacy} />

      <PlanAuditTable data={data} privacy={privacy} />
    </div>
  );
};
