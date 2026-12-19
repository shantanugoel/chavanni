import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import { OverviewAllocation } from "./OverviewAllocation";

vi.mock("../../charts/echartsLoader", () => ({
  loadECharts: () => Promise.reject(new Error("Failed to load ECharts")),
}));

type OverviewResponse = components["schemas"]["OverviewResponse"];

describe("OverviewAllocation chart load failure", () => {
  it("tells the user when the Asset Mix chart cannot be loaded", async () => {
    const data = {
      asset_mix: [
        { label: "Direct Stocks", value: "1000", pct: "100" },
      ],
      market_cap_mix: [],
      sector_mix: [],
      net_worth: "1000",
    } as unknown as OverviewResponse;
    render(<OverviewAllocation data={data} privacy={false} themeKey="light" />);
    const alert = await waitFor(() => screen.getByRole("alert"));
    expect(alert.textContent).toContain("This chart could not be loaded.");
    // The total and the list of classes stay: only the ring is missing.
    expect(screen.getByText("Total")).toBeTruthy();
    expect(screen.getByText("Direct Stocks")).toBeTruthy();
    expect(screen.getByText("100%")).toBeTruthy();
    expect(alert.querySelector("button")?.textContent).toBe("Reload page");
  });
});
