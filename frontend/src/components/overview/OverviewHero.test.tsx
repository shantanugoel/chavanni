import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import { OverviewHero } from "./OverviewHero";

type OverviewResponse = components["schemas"]["OverviewResponse"];

const hero = (privacy: boolean, counts: Partial<OverviewResponse> = {}, onNavigate = vi.fn()) =>
  render(
    <OverviewHero
      data={
        {
          net_worth: "512000",
          total_invested: "10000",
          total_gain: "2000",
          fd_snapshot_value: "500000",
          twr_pct: "12.0",
          benchmark_twr_pct: "10.0",
          benchmark_label: "Nifty 50 (no dividends)",
          holdings_count: 2,
          cost_unknown_count: 0,
          unpriced_count: 0,
          xirr_excluded_count: 1,
          ...counts,
        } as unknown as OverviewResponse
      }
      privacy={privacy}
      syncing={false}
      onNavigate={onNavigate}
      onSyncAll={vi.fn()}
    />
  );

describe("OverviewHero", () => {
  it("says how much Invested leaves out and which Nifty figure is compared", () => {
    const { container, unmount } = hero(false);
    expect(screen.getByText("Leaves out ₹5.00 L of FD balances")).toBeTruthy();
    expect(container.textContent).toContain("Nifty 50 (no dividends): +10.0%");
    unmount();
    // Privacy mode hides that amount too.
    expect(hero(true).container.textContent).not.toContain("5.00");
  });

  it("counts holdings without a price apart from those without an exchange rate", () => {
    const text = hero(false, { unpriced_count: 3, rate_missing_count: 1 }).container.textContent;
    expect(text).toContain("2 without a price.");
    expect(text).toContain("1 without an exchange rate.");
  });

  it("names the shares TWR leaves out for a split date and opens each one", () => {
    const onNavigate = vi.fn();
    const { container } = hero(
      false,
      {
        twr_split_date_shares: [
          { instrument_id: 7, name: "AMD Inc" },
          { instrument_id: 3, name: "NVIDIA Corp" },
        ],
      },
      onNavigate
    );
    expect(container.textContent).toContain(
      "Split date needs checking, so TWR leaves out AMD Inc, NVIDIA Corp."
    );
    fireEvent.click(screen.getByRole("button", { name: "NVIDIA Corp" }));
    expect(onNavigate).toHaveBeenCalledWith("holdings", { instrumentId: 3 });
  });
});
