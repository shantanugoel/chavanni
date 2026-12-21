import React, { useEffect, useMemo, useRef, useState } from "react";
import type { ECharts } from "echarts";
import type { components } from "../../api/schema";
import { loadECharts } from "../../charts/echartsLoader";
import { LedgerChart } from "../../charts/LedgerChart";
import { readChartTokens } from "../../charts/theme";
import { Money } from "../money/Money";
import { fmtCompactInr, overviewPalette } from "../../lib/overview";
import { buildSectorBarOption } from "../../lib/overviewCharts";
import { Button } from "../ui/Button";
import { CardHeader } from "../ui/CardHeader";
import { Meter, Swatch } from "../ui/Meter";
import { SegmentedControl } from "../ui/SegmentedControl";
import { ScrollArea } from "../ui/ScrollArea";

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
              radius: ["66%", "92%"],
              center: ["50%", "50%"],
              label: { show: false },
              itemStyle: { borderColor: tokens.surfaceRaised, borderWidth: 3, borderRadius: 5 },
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
  const breakdownControl = (
    <SegmentedControl
      ariaLabel="Equity breakdown"
      value={breakdownMode}
      onChange={setBreakdownMode}
      options={[
        { value: "cap", label: "Market Cap" },
        { value: "sector", label: "Top Sectors" },
      ]}
    />
  );
  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
      <section className="cv-card flex min-w-0 flex-col p-4">
        <CardHeader
          className="mb-4"
          title="Asset Mix"
          description={`Across ${assetMix.length} asset ${assetMix.length === 1 ? "class" : "classes"}`}
          actions={
            <Button aria-pressed={assetShowTable} onClick={() => setAssetShowTable((v) => !v)}>
              {assetShowTable ? `Chart (${assetMix.length})` : "Show as table"}
            </Button>
          }
        />

        {assetShowTable ? (
          <ShareTable label="Category" rows={assetMix} privacy={privacy} />
        ) : (
          <>
            <div className="my-auto grid grid-cols-1 items-center gap-4 sm:grid-cols-[168px_minmax(0,1fr)]">
              <div className="relative flex h-[168px] w-full items-center justify-center">
                <div ref={donutRef} className="h-full w-full" />
                <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center px-2 text-center">
                  <span className="text-2xs text-ink-muted">Total</span>
                  <span className="max-w-[6.5rem] text-sm font-medium leading-tight text-ink">
                    {data.net_worth !== null ? fmtCompactInr(Number(data.net_worth), privacy) : "—"}
                  </span>
                </div>
              </div>
              <div className="min-w-0 space-y-2.5">
                {assetMix.map((s, idx) => (
                  <div key={s.label} className="flex min-w-0 items-center justify-between gap-2 text-sm">
                    <div className="flex min-w-0 items-center gap-2">
                      <Swatch color={assetPalette[idx % assetPalette.length]} />
                      <span className="truncate text-ink-body" title={s.label}>
                        {s.label}
                      </span>
                    </div>
                    <div className="flex shrink-0 items-center gap-2">
                      <span className="hidden text-xs text-ink-muted min-[1520px]:inline">
                        {fmtCompactInr(Number(s.value), privacy)}
                      </span>
                      <span className="w-12 text-right font-medium">{s.pct}%</span>
                    </div>
                  </div>
                ))}
              </div>
            </div>
            {assetChartError && (
              <div
                role="alert"
                className="mt-2 flex flex-wrap items-center justify-center gap-2 text-xs text-ink-muted"
              >
                <span>This chart could not be loaded.</span>
                <Button onClick={() => window.location.reload()}>Reload page</Button>
              </div>
            )}
          </>
        )}
      </section>

      {breakdownMode === "sector" ? (
        <LedgerChart
          title="Top Sector Exposure"
          subtitle="Look-through equity sector breakdown"
          ariaSummary="Equity breakdown by sector."
          height={200}
          headingLevel={2}
          themeKey={`${themeKey}-sector-${privacy}`}
          buildOption={sectorBarOption}
          emptyMessage="No equity sector data in this scope yet. Run Sync feeds or MF Monthly Holdings to populate sectors."
          headerExtra={breakdownControl}
          tableHeaders={["Sector", "Value (₹)", "Share"]}
          tableRows={sectorMix.map((s) => [
            s.label,
            privacy ? "₹ •••••" : Number(s.value).toLocaleString("en-IN"),
            `${s.pct}%`,
          ])}
        />
      ) : (
        <section className="cv-card flex min-w-0 flex-col p-4">
          <CardHeader
            className="mb-4"
            title="Equity Market Cap Mix"
            description="Direct stocks & equity funds"
            actions={
              <>
                {breakdownControl}
                <Button aria-pressed={capShowTable} onClick={() => setCapShowTable((v) => !v)}>
                  {capShowTable ? `Visual (${capMix.length})` : "Show as table"}
                </Button>
              </>
            }
          />

          {capShowTable ? (
            <ShareTable label="Market Cap" rows={capMix} privacy={privacy} />
          ) : capMix.length === 0 ? (
            <div className="py-10 text-center text-xs text-ink-muted">
              No equity market-cap data in this scope.
            </div>
          ) : (
            <div className="my-auto space-y-4">
              {capMix.map((s, idx) => {
                const color = assetPalette[idx % assetPalette.length];
                return (
                  <div key={s.label} className="space-y-1.5">
                    <div className="flex items-baseline justify-between gap-2 text-sm">
                      <span className="text-ink-body">
                        {s.label} <span className="text-xs text-ink-muted">{s.pct}%</span>
                      </span>
                      <span className="font-medium">{fmtCompactInr(Number(s.value), privacy)}</span>
                    </div>
                    <Meter percent={Number(s.pct)} color={color} size="lg" />
                  </div>
                );
              })}
            </div>
          )}
        </section>
      )}
    </div>
  );
};

const ShareTable: React.FC<{
  label: string;
  rows: Array<{ label: string; value: string; pct: string }>;
  privacy: boolean;
}> = ({ label, rows, privacy }) => (
  <ScrollArea label={`${label} shares`} className="max-h-[240px]">
    <table className="cv-ledger-table cv-ledger-table-compact">
      <thead>
        <tr>
          <th>{label}</th>
          <th className="num">Value</th>
          <th className="num">Share</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((s) => (
          <tr key={s.label}>
            <td className="font-medium">{s.label}</td>
            <td className="num">
              <Money value={s.value} privacy={privacy} />
            </td>
            <td className="num">{s.pct}%</td>
          </tr>
        ))}
      </tbody>
    </table>
  </ScrollArea>
);
