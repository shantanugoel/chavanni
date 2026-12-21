export interface ChartTokens {
  ink: string;
  inkMuted: string;
  rule: string;
  brand: string;
  gain: string;
  loss: string;
  surfaceRaised: string;
  isDark: boolean;
  palette: string[];
  areaFrom: string;
  areaTo: string;
  fontFamily: string;
}

/** ECharts cannot read CSS variables, so the theme tokens are resolved here when a chart draws. */
export function readChartTokens(): ChartTokens {
  const styles = getComputedStyle(document.documentElement);
  const get = (name: string) => styles.getPropertyValue(name).trim();

  return {
    ink: get("--cv-ink"),
    inkMuted: get("--cv-ink-muted"),
    rule: get("--cv-rule"),
    brand: get("--cv-brand"),
    gain: get("--cv-gain"),
    loss: get("--cv-loss"),
    surfaceRaised: get("--cv-surface-raised"),
    isDark: document.documentElement.getAttribute("data-theme") === "dark",
    palette: [1, 2, 3, 4, 5, 6].map((n) => get(`--cv-chart-${n}`)),
    areaFrom: get("--cv-chart-area-from"),
    areaTo: get("--cv-chart-area-to"),
    fontFamily: get("--font-sans"),
  };
}
