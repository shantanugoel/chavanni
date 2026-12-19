import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { components } from "../api/schema";
import { HoldingsPage } from "./HoldingsPage";

type HoldingDto = components["schemas"]["HoldingDto"];

const exact = { state: "exact", reasons: [] };
const holding = (id: number, name: string, gain: string) =>
  ({
    instrument_id: id,
    name,
    isin: null,
    ticker: null,
    kind: "stock",
    units: "10",
    cost_basis: "1000",
    market_value: String(1000 + Number(gain)),
    unrealized_gain: gain,
    quality: exact,
  }) as unknown as HoldingDto;

const page = (holdings: HoldingDto[]) => {
  const done = vi.fn().mockResolvedValue(undefined);
  return render(
    <HoldingsPage
      holdings={holdings}
      lots={[]}
      events={[]}
      unmatchedSales={[]}
      privacy={false}
      onSelectInstrument={vi.fn()}
      onOpenManualPanel={vi.fn()}
      onOpenInbox={vi.fn()}
      onEditEvent={done}
      onDeleteEvent={done}
      onBulkDeleteEvents={done}
      onRemoveInstrument={done}
    />
  );
};

describe("HoldingsPage positions", () => {
  it("keeps the chosen filter after a visit to another tab", () => {
    page([holding(1, "Winner Ltd", "200"), holding(2, "Loser Ltd", "-100")]);
    expect(screen.getByText("Winner Ltd")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "In loss" }));
    expect(screen.queryByText("Winner Ltd")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Open lots/ }));
    fireEvent.click(screen.getByRole("button", { name: /^Positions/ }));
    expect(screen.getByText("Loser Ltd")).toBeTruthy();
    expect(screen.queryByText("Winner Ltd")).toBeNull();
  });

  it("shows the totals only when something is held", () => {
    const { unmount } = page([holding(1, "Winner Ltd", "200")]);
    expect(screen.getByText("· click row")).toBeTruthy();
    unmount();
    page([]);
    expect(screen.queryByText("· click row")).toBeNull();
  });
});
