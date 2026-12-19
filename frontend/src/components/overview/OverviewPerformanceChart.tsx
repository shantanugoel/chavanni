import React, { useMemo, useState } from "react";
import type { components } from "../../api/schema";
import { LedgerChart } from "../../charts/LedgerChart";
import { buildHeroChartOption } from "../../lib/overviewCharts";
import { PERIODS } from "../../lib/overview";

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
  );
};
