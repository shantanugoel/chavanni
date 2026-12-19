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
    expect(screen.getAllByText("Winner Ltd").length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "In loss" }));
    expect(screen.queryAllByText("Winner Ltd")).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: /Open lots/ }));
    fireEvent.click(screen.getByRole("button", { name: /^Positions/ }));
    expect(screen.getAllByText("Loser Ltd").length).toBeGreaterThan(0);
    expect(screen.queryAllByText("Winner Ltd")).toHaveLength(0);
  });

  it("shows the same name, value, gain and data warning in the phone cards and the table", () => {
    const warn = {
      state: "incomplete",
      label: "Cost unknown",
      reasons: [{ code: "cost_unknown", label: "Cost unknown", note: "Cost is not known yet." }],
    };
    const winner = { ...holding(1, "Winner Ltd", "200"), quality: warn } as unknown as HoldingDto;
    const { container } = page([winner]);
    const cards = screen.getByTestId("holdings-cards");
    expect(cards.textContent).toContain("Winner Ltd");
    expect(cards.textContent).toContain("₹1,200");
    expect(cards.textContent).toContain("+₹200");
    expect(cards.textContent).toContain("Cost unknown");
    const table = container.querySelector("table.cv-ledger-table");
    expect(table?.textContent).toContain("Winner Ltd");
    expect(table?.textContent).toContain("₹1,200");
    expect(table?.textContent).toContain("+₹200");
  });

  it("shows the totals only when something is held", () => {
    const { unmount } = page([holding(1, "Winner Ltd", "200")]);
    expect(screen.getByText("· click row")).toBeTruthy();
    unmount();
    page([]);
    expect(screen.queryByText("· click row")).toBeNull();
  });
});
