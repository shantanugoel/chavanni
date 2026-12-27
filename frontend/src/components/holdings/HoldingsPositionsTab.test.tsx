import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import { HoldingsPositionsTab } from "./HoldingsPositionsTab";

type HoldingDto = components["schemas"]["HoldingDto"];

function renderHolding(over: Record<string, unknown>, codes: string[]) {
  const holding = {
    instrument_id: 1,
    name: "Sample Share",
    kind: "equity",
    units: "10",
    avg_cost: null,
    cost_basis: null,
    market_value: null,
    latest_price: null,
    unrealized_gain: null,
    fx_missing_date: null,
    quality: {
      state: "unknown",
      label: "Unknown",
      reasons: codes.map((code) => ({ code, count: 1 })),
    },
    ...over,
  } as unknown as HoldingDto;
  return render(
    <HoldingsPositionsTab
      holdings={[holding]}
      unmatchedSales={[]}
      privacy={false}
      onSelectInstrument={vi.fn()}
      posFilter="all"
      onPosFilter={vi.fn()}
    />
  );
}

describe("HoldingsPositionsTab unknown figures", () => {
  it.each([
    ["a saved price with no rate", { fx_missing_date: "2019-07-01" }, ["fx_rate_missing"], "an exchange rate"],
    ["no price", {}, ["price_missing"], "a price"],
    ["a cost waiting on a rate", { market_value: "100" }, ["fx_rate_missing"], "an exchange rate"],
    ["an unknown cost", { market_value: "100" }, ["cost_unknown", "fx_rate_missing"], "the cost"],
  ])("says what %s is waiting on", (_case, over, codes, need) => {
    renderHolding(over, codes);
    expect(screen.getAllByTitle(`Needs ${need}: not guessed`).length).toBeGreaterThan(0);
  });
});
