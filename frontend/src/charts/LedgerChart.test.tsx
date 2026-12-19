import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LedgerChart } from "./LedgerChart";

const echartsMock = vi.hoisted(() => ({ init: vi.fn() }));

vi.mock("./echartsLoader", () => ({
  loadECharts: async () => ({ init: echartsMock.init }),
}));

describe("LedgerChart table view", () => {
  beforeEach(() => {
    vi.stubGlobal(
      "ResizeObserver",
      class {
        observe() {}
        disconnect() {}
      }
    );
    echartsMock.init.mockReset();
    echartsMock.init.mockImplementation((el: HTMLElement) => {
      const root = document.createElement("div");
      root.textContent = "drawn chart";
      el.appendChild(root);
      return {
        setOption: vi.fn(),
        resize: vi.fn(),
        dispose: () => el.replaceChildren(),
      };
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("shows the table after a chart has been drawn and keeps it when toggling back", async () => {
    const user = userEvent.setup();
    render(
      <LedgerChart
        title="Price history"
        ariaSummary="Price history chart"
        themeKey="light"
        buildOption={() => ({})}
        tableHeaders={["Date", "Price (₹)"]}
        tableRows={[
          ["2026-01-01", "100.00"],
          ["2026-01-02", "101.00"],
        ]}
      />
    );

    await waitFor(() => expect(screen.getByText("drawn chart")).toBeTruthy());

    const showTable = screen.getByRole("button", { name: "Show as table" });
    await user.click(showTable);
    expect(screen.getByRole("columnheader", { name: "Date" })).toBeTruthy();
    expect(screen.getByText("2026-01-01")).toBeTruthy();
    expect(screen.getByText("101.00")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Chart (2)" }));
    await waitFor(() => expect(screen.getByText("drawn chart")).toBeTruthy());
    await user.click(screen.getByRole("button", { name: "Show as table" }));
    expect(screen.getByText("2026-01-02")).toBeTruthy();
  });
});
