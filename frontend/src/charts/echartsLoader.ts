import type * as echarts from "echarts";

let echartsPromise: Promise<typeof echarts> | null = null;

/**
 * Load ECharts only when a chart actually renders, not with every page. One promise is shared by
 * all charts so the library's chunk is fetched once.
 */
export function loadECharts(): Promise<typeof echarts> {
  if (!echartsPromise) {
    echartsPromise = import("echarts");
  }
  return echartsPromise;
}
