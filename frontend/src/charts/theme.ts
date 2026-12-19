export interface ChartTokens {
  ink: string;
  inkMuted: string;
  rule: string;
  accent: string;
  accentSoft: string;
  gold: string;
  gain: string;
  loss: string;
  warning: string;
  surfaceRaised: string;
  surfaceSunken: string;
  isDark: boolean;
  palette: string[];
  areaFrom: string;
  areaTo: string;
}

export function readChartTokens(): ChartTokens {
  const styles = getComputedStyle(document.documentElement);
  const get = (name: string, fallback: string) =>
    styles.getPropertyValue(name).trim() || fallback;
  const accent = get("--cv-accent", "#0f5c4d");
  const accentSoft = get("--cv-accent-soft", "#e6f2ef");
  const gold = get("--cv-gold", "#875917");
  const gain = get("--cv-gain", "#136f4a");
  const warning = get("--cv-warning", "#945604");
  const isDark = document.documentElement.getAttribute("data-theme") === "dark";
  const palette = [1, 2, 3, 4, 5, 6].map((n) =>
    get(`--cv-chart-${n}`, isDark ? "#38b296" : "#0f5c4d")
  );

  return {
    ink: get("--cv-ink", "#161816"),
    inkMuted: get("--cv-ink-muted", "#5f625d"),
    rule: get("--cv-rule", "#e4dfd4"),
    accent,
    accentSoft,
    gold,
    gain,
    loss: get("--cv-loss", "#b83b2e"),
    warning,
    surfaceRaised: get("--cv-surface-raised", "#ffffff"),
    surfaceSunken: get("--cv-surface-sunken", "#eeebe2"),
    isDark,
    palette,
    areaFrom: get("--cv-chart-area-from", isDark ? "rgba(56,178,150,0.22)" : "rgba(15,92,77,0.16)"),
    areaTo: get("--cv-chart-area-to", "rgba(15,92,77,0)"),
  };
}
