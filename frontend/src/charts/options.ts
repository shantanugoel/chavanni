import type { ChartTokens } from "./theme";

/** Shared chart styling, so every chart has the same axes, grid lines, legend and tooltip. */

export const chartTooltip = (tokens: ChartTokens) => ({
  trigger: "axis" as const,
  backgroundColor: tokens.surfaceRaised,
  borderColor: tokens.rule,
  borderRadius: 10,
  padding: [8, 12],
  textStyle: { color: tokens.ink, fontSize: 12, fontFamily: tokens.fontFamily },
});

export const chartLegend = (tokens: ChartTokens) => ({
  top: 0,
  right: 0,
  icon: "roundRect",
  itemWidth: 10,
  itemHeight: 10,
  itemGap: 16,
  textStyle: { color: tokens.inkMuted, fontSize: 12, fontFamily: tokens.fontFamily },
});

export const categoryAxis = (tokens: ChartTokens, data: string[]) => ({
  type: "category" as const,
  data,
  axisLine: { lineStyle: { color: tokens.rule } },
  axisTick: { show: false },
  axisLabel: { color: tokens.inkMuted, fontSize: 11, fontFamily: tokens.fontFamily },
});

export const valueAxis = (
  tokens: ChartTokens,
  formatter?: string | ((value: number) => string)
) => ({
  type: "value" as const,
  axisLabel: {
    color: tokens.inkMuted,
    fontSize: 11,
    fontFamily: tokens.fontFamily,
    ...(formatter ? { formatter } : {}),
  },
  splitLine: { lineStyle: { color: tokens.rule } },
});

export const areaGradient = (tokens: ChartTokens) => ({
  type: "linear" as const,
  x: 0,
  y: 0,
  x2: 0,
  y2: 1,
  colorStops: [
    { offset: 0, color: tokens.areaFrom },
    { offset: 1, color: tokens.areaTo },
  ],
});
