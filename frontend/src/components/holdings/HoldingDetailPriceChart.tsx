import React, { useMemo } from "react";
import type { components } from "../../api/schema";
import { LedgerChart } from "../../charts/LedgerChart";
import { areaGradient, categoryAxis, chartTooltip, valueAxis } from "../../charts/options";
import type { ChartTokens } from "../../charts/theme";

type HoldingDetailResponse = components["schemas"]["HoldingDetailResponse"];

export const HoldingDetailPriceChart: React.FC<{
  detail: HoldingDetailResponse;
  privacy: boolean;
  themeKey: string;
}> = ({ detail, privacy, themeKey }) => {
  const detailPriceOption = useMemo(() => {
    const hist = detail?.price_history || [];
    return (tokens: ChartTokens) => {
      return {
        tooltip: {
          ...chartTooltip(tokens),
          ...(privacy ? { valueFormatter: () => "₹ •••••" } : {}),
        },
        grid: { left: 48, right: 12, top: 12, bottom: 24 },
        xAxis: categoryAxis(tokens, hist.map((p) => p.as_of)),
        yAxis: { ...valueAxis(tokens, privacy ? () => "₹••••" : undefined), scale: true },
        series: [
          {
            name: "Price / NAV",
            type: "line" as const,
            showSymbol: false,
            lineStyle: { color: tokens.brand, width: 2 },
            areaStyle: { color: areaGradient(tokens) },
            data: hist.map((p) => Number(p.price)),
          },
        ],
      };
    };
  }, [detail, privacy]);

  if (detail.price_history.length <= 1) return null;
  return (
            <LedgerChart
              title="Price / NAV history"
              ariaSummary="Historical price chart"
              height={170}
              themeKey={`${themeKey}-${privacy}`}
              buildOption={detailPriceOption}
              tableHeaders={["Date", "Price (₹)", "Source"]}
              tableRows={detail.price_history
                .slice(-20)
                .reverse()
                .map((p) => [p.as_of, privacy ? "₹ •••••" : p.price, p.source])}
            />
  );
};
