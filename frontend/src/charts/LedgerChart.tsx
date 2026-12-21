import type { ECharts, EChartsOption } from "echarts";
import React, { useEffect, useRef, useState } from "react";
import { loadECharts } from "./echartsLoader";
import { readChartTokens } from "./theme";
import { Button } from "../components/ui/Button";
import { CardHeader } from "../components/ui/CardHeader";
import { ScrollArea } from "../components/ui/ScrollArea";

export interface LedgerChartProps {
  title: string;
  subtitle?: string;
  ariaSummary: string;
  height?: number;
  /** Heading level matching the surrounding page (defaults to h3 for panels). */
  headingLevel?: 2 | 3;
  themeKey: string;
  buildOption: (tokens: ReturnType<typeof readChartTokens>) => EChartsOption;
  tableHeaders: string[];
  tableRows: Array<Array<string | number>>;
  headerExtra?: React.ReactNode;
  emptyMessage?: string;
}

export const LedgerChart: React.FC<LedgerChartProps> = ({
  title,
  subtitle,
  ariaSummary,
  height = 240,
  headingLevel = 3,
  themeKey,
  buildOption,
  tableHeaders,
  tableRows,
  headerExtra,
  emptyMessage,
}) => {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<ECharts | null>(null);
  const buildOptionRef = useRef(buildOption);
  buildOptionRef.current = buildOption;
  const [showTable, setShowTable] = useState(false);
  const [chartError, setChartError] = useState(false);

  const isEmptyState = !showTable && tableRows.length === 0 && Boolean(emptyMessage);

  useEffect(() => {
    if (showTable || isEmptyState || !containerRef.current) return;
    const el = containerRef.current;
    let cancelled = false;
    let chart: ECharts | null = null;
    let ro: ResizeObserver | null = null;
    setChartError(false);

    loadECharts()
      .then((echarts) => {
        if (cancelled) return;
        chart = echarts.init(el, undefined, { renderer: "svg" });
        chartRef.current = chart;

        const tokens = readChartTokens();
        chart.setOption(buildOptionRef.current(tokens), true);

        ro = new ResizeObserver(() => {
          chart?.resize();
        });
        ro.observe(el);
      })
      .catch(() => {
        if (!cancelled) setChartError(true);
      });

    return () => {
      cancelled = true;
      ro?.disconnect();
      chart?.dispose();
      if (chartRef.current === chart) chartRef.current = null;
    };
  }, [showTable, isEmptyState, themeKey]);

  useEffect(() => {
    if (showTable || isEmptyState || !chartRef.current) return;
    const tokens = readChartTokens();
    chartRef.current.setOption(buildOption(tokens), true);
  }, [showTable, isEmptyState, themeKey, buildOption]);


  return (
    <section className="cv-card p-4 min-w-0">
      <CardHeader
        as={headingLevel === 2 ? "h2" : "h3"}
        className="mb-4"
        title={title}
        description={subtitle}
        actions={
          <>
            {headerExtra}
            <Button aria-pressed={showTable} onClick={() => setShowTable((v) => !v)}>
              {showTable ? `Chart (${tableRows.length})` : "Show as table"}
            </Button>
          </>
        }
      />

      {showTable ? (
        <ScrollArea
          key="chart-table"
          label={`${title} data table`} className="max-h-[300px]"
        >
          <table className="cv-ledger-table cv-ledger-table-compact">
            <thead>
              <tr>
                {tableHeaders.map((h, i) => (
                  <th key={h} className={i > 0 ? "num" : ""}>
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {tableRows.length === 0 ? (
                <tr>
                  <td
                    colSpan={tableHeaders.length}
                    className="text-center py-6 text-ink-muted"
                  >
                    No data points available for this period yet.
                  </td>
                </tr>
              ) : (
                tableRows.map((row, idx) => (
                  <tr key={idx}>
                    {row.map((cell, ci) => (
                      <td key={ci} className={ci > 0 ? "num" : ""}>
                        {cell}
                      </td>
                    ))}
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </ScrollArea>
      ) : isEmptyState ? (
        <div
          key="chart-empty"
          style={{ minHeight: `${height}px` }}
          className="flex items-center justify-center text-center px-4 text-xs text-ink-muted"
        >
          {emptyMessage}
        </div>
      ) : chartError ? (
        <div
          key="chart-error"
          role="alert"
          style={{ minHeight: `${height}px` }}
          className="flex flex-col items-center justify-center gap-2 text-center px-4 text-xs text-ink-muted"
        >
          <span>This chart could not be loaded.</span>
          <Button
            onClick={() => window.location.reload()}
            variant="secondary"
            size="sm"
          >
            Reload page
          </Button>
        </div>
      ) : (
        <div
          key="chart-canvas"
          ref={containerRef}
          role="img"
          aria-label={ariaSummary}
          style={{ width: "100%", height: `${height}px` }}
        />
      )}
    </section>
  );
};
