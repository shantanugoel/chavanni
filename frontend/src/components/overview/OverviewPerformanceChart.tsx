import React, { useMemo, useState } from "react";
import type { components } from "../../api/schema";
import { LedgerChart } from "../../charts/LedgerChart";
import { buildHeroChartOption } from "../../lib/overviewCharts";
import { PERIODS } from "../../lib/overview";
import { SegmentedControl } from "../ui/SegmentedControl";

type OverviewResponse = components["schemas"]["OverviewResponse"];

export const OverviewPerformanceChart: React.FC<{
  series: OverviewResponse["twr_series"];
  selectedPeriod: string;
  onSelectPeriod: (period: string) => void;
  themeKey: string;
  privacy: boolean;
}> = ({ series, selectedPeriod, onSelectPeriod, themeKey, privacy }) => {
  const [perfMode, setPerfMode] = useState<"twr" | "wealth">("twr");
  const heroChartOption = useMemo(
    () => buildHeroChartOption(series, perfMode, privacy),
    [series, perfMode, privacy]
  );
  return (
          <LedgerChart
            title={
              perfMode === "twr"
                ? "Time-Weighted Return vs Nifty 50 TRI"
                : "Portfolio Growth vs Net Invested"
            }
            subtitle={`Period: ${selectedPeriod} · Daily mark-to-market replay`}
            ariaSummary="Chart comparing portfolio performance against Nifty 50 TRI and invested capital."
            height={265}
            headingLevel={2}
            themeKey={`${themeKey}-${perfMode}-${privacy}-${selectedPeriod}`}
            buildOption={heroChartOption}
            headerExtra={
              <div className="flex min-w-0 max-w-full flex-wrap items-center gap-2">
                <SegmentedControl
                  ariaLabel="Chart period"
                  value={selectedPeriod}
                  onChange={onSelectPeriod}
                  options={PERIODS.map((p) => ({ value: p, label: p }))}
                />
                <SegmentedControl
                  ariaLabel="Chart measure"
                  value={perfMode}
                  onChange={setPerfMode}
                  options={[
                    { value: "twr", label: "Returns vs Nifty 50" },
                    { value: "wealth", label: "Wealth Growth (₹)" },
                  ]}
                />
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
  );
};
