import { describe, expect, it } from "vitest";
import type { ChartTokens } from "../charts/theme";
import {
  buildHeroChartOption,
  buildMonthlyCashflowOption,
  buildSectorBarOption,
} from "./overviewCharts";
import type { components } from "../api/schema";

type Month = components["schemas"]["MonthlyCashflowDto"];

const tokens = {
  surfaceRaised: "#fff",
  rule: "#ccc",
  ink: "#000",
  inkMuted: "#666",
  gain: "#080",
  loss: "#a00",
} as unknown as ChartTokens;

describe("buildMonthlyCashflowOption", () => {
  it("marks an unclear month visibly and leaves clear months plain", () => {
    const mk = (y: number, m: number) => [String(y), String(m).padStart(2, "0")].join("-");
    const months: Month[] = [
      { month_key: mk(2026, 2), label: "Feb 26", inflow: "0", outflow: "0", net: "0", unclear: false },
      {
        month_key: mk(2026, 3),
        label: "Mar 26",
        inflow: "0",
        outflow: "0",
        net: "0",
        unclear: true,
        note: "Transfers between family members in this month could not be matched; their amounts are left out.",
      },
    ];
    const option = buildMonthlyCashflowOption(months, false)(tokens) as unknown as {
      xAxis: { data: string[] };
    };
    expect(option.xAxis.data).toEqual(["Feb 26", "Mar 26 *"]);
  });
});

describe("buildHeroChartOption", () => {
  it("places points by date, names the benchmark it is given and heads the tooltip with the day", () => {
    const point = (as_of: string, benchmark_pct: string | null) => ({
      as_of,
      portfolio_value: "100",
      invested: "90",
      twr_pct: "1.5",
      benchmark_pct,
    });
    const day = (y: number, m: number, d: number) =>
      [String(y), String(m).padStart(2, "0"), String(d).padStart(2, "0")].join("-");
    const first = day(2020, 1, 1);
    const last = day(2024, 6, 30);
    const series = [point(first, null), point(last, "2.5")];
    const option = buildHeroChartOption(series, "twr", false, "Nifty 50 (no dividends)")(
      tokens
    ) as unknown as {
      xAxis: { type: string; axisPointer: { label: { formatter: (p: { value: number }) => string } } };
      series: { name: string; data: unknown[] }[];
    };
    expect(option.xAxis.type).toBe("time");
    expect(option.series[1].name).toBe("Nifty 50 (no dividends)");
    expect(option.series[1].data).toEqual([
      [first, null],
      [last, 2.5],
    ]);
    // ECharts reads a plain date as local midnight.
    const midnight = new Date(2024, 5, 30).getTime();
    expect(option.xAxis.axisPointer.label.formatter({ value: midnight })).toBe("30 Jun 2024");
  });
});

describe("buildSectorBarOption", () => {
  it("shortens a long sector name on the axis and keeps its name and amount in the tooltip", () => {
    const mix = [{ label: "Information Technology", value: "250000.00", pct: "62.5" }];
    const option = buildSectorBarOption(mix, false)(tokens) as unknown as {
      tooltip: { formatter: (p: { name: string; value: number }[]) => string };
      yAxis: { data: string[]; axisLabel: { formatter: (name: string) => string } };
    };
    const [name] = option.yAxis.data;
    expect(option.tooltip.formatter([{ name, value: 62.5 }])).toBe(
      "<strong>Information Technology</strong><br/>62.5% (₹2.50 L)"
    );
    expect(option.yAxis.axisLabel.formatter(name)).toBe("Information Technol…");
  });
});
