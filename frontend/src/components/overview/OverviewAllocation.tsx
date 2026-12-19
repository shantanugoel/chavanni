import React, { useEffect, useMemo, useRef, useState } from "react";
import type { ECharts } from "echarts";
import type { components } from "../../api/schema";
import { loadECharts } from "../../charts/echartsLoader";
import { LedgerChart } from "../../charts/LedgerChart";
import { readChartTokens } from "../../charts/theme";
import { Money } from "../money/Money";
import { fmtCompactInr, overviewPalette } from "../../lib/overview";
import { buildSectorBarOption } from "../../lib/overviewCharts";

type OverviewResponse = components["schemas"]["OverviewResponse"];

export const OverviewAllocation: React.FC<{
  data: OverviewResponse;
  privacy: boolean;
  themeKey: string;
}> = ({ data, privacy, themeKey }) => {
  const [breakdownMode, setBreakdownMode] = useState<"cap" | "sector">("cap");
  const [assetShowTable, setAssetShowTable] = useState(false);
  const [capShowTable, setCapShowTable] = useState(false);
  const [assetChartError, setAssetChartError] = useState(false);
  const donutRef = useRef<HTMLDivElement | null>(null);
  const assetMix = useMemo(() => data.asset_mix || [], [data.asset_mix]);
  const capMix = useMemo(() => data.market_cap_mix || [], [data.market_cap_mix]);
  const sectorMix = useMemo(() => data.sector_mix || [], [data.sector_mix]);
  const assetPalette = overviewPalette();
  const sectorBarOption = useMemo(
    () => buildSectorBarOption(sectorMix, privacy),
    [sectorMix, privacy]
  );
  useEffect(() => {
    if (assetShowTable || !donutRef.current || assetMix.length === 0) return;
    const el = donutRef.current;
    let cancelled = false;
    let chart: ECharts | null = null;
    let ro: ResizeObserver | null = null;
    setAssetChartError(false);
    void loadECharts()
      .then((echarts) => {
        if (cancelled || !el.isConnected) return;
        chart = echarts.init(el, undefined, { renderer: "svg" });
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
        ro = new ResizeObserver(() => chart?.resize());
        ro.observe(el);
      })
      .catch(() => {
        // The rest of Overview stays usable if the chart chunk cannot be loaded.
        if (!cancelled) setAssetChartError(true);
      });
    return () => {
      cancelled = true;
      ro?.disconnect();
      chart?.dispose();
    };
  }, [assetMix, assetShowTable, themeKey, privacy]);
  return (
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
                <div className="overflow-auto max-h-[240px] border border-[var(--cv-rule)] rounded-[6px]" tabIndex={0}>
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
                <>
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
                  {assetChartError && (
                    <div
                      role="alert"
                      className="mt-2 flex flex-wrap items-center justify-center gap-2 text-[12px] text-[var(--cv-ink-muted)]"
                    >
                      <span>This chart could not be loaded.</span>
                      <button
                        type="button"
                        onClick={() => window.location.reload()}
                        className="px-3 py-1 rounded-[5px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] text-[12px] font-semibold text-[var(--cv-ink)]"
                      >
                        Reload page
                      </button>
                    </div>
                  )}
                </>
              )}
            </section>

            {/* Market Cap Proportional Strip OR Sector Horizontal Bars */}
            {breakdownMode === "sector" ? (
              <LedgerChart
                title="Top Sector Exposure"
                subtitle="Look-through equity sector breakdown"
                ariaSummary="Equity breakdown by sector."
                height={200}
                headingLevel={2}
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
                  <div className="overflow-auto max-h-[220px] border border-[var(--cv-rule)] rounded-[6px]" tabIndex={0}>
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
  );
};
