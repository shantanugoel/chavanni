import { describe, expect, it } from "vitest";
import type { ChartTokens } from "../charts/theme";
import { buildMonthlyCashflowOption } from "./overviewCharts";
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
