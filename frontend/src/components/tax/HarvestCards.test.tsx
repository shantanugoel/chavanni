import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { components } from "../../api/schema";
import { HarvestLeftOutCard } from "./HarvestCards";

type HarvestLeftOutDto = components["schemas"]["HarvestLeftOutDto"];

const leftOut: HarvestLeftOutDto = {
  account_id: 1,
  account_label: "Zerodha · ZRD-01",
  instrument_id: 2,
  instrument_name: "Asian Paints Ltd",
  isin: "INE021A01026",
  kind: "equity",
  units: "10",
  reasons: [
    {
      code: "gain_above_room",
      message:
        "Even one unit would add a gain of ₹39.78 (₹39.78 per unit), more than the ₹1000.00 tax-free room left.",
    },
    { code: "other", message: "Minimum ticket is ₹0.01." },
  ],
  locked_units: "0",
};

describe("HarvestLeftOutCard privacy", () => {
  it("masks every amount in the left-out reasons when privacy mode is on", () => {
    render(<HarvestLeftOutCard e={leftOut} privacy />);
    const text = document.body.textContent ?? "";
    expect(text).toContain("₹••••");
    expect(text).not.toMatch(/₹\s*[\d,]/);
    expect(text).not.toContain("39.78");
    expect(text).not.toContain("0.01");
    expect(text).not.toContain("1000.00");
  });

  it("shows the full amounts when privacy mode is off", () => {
    render(<HarvestLeftOutCard e={leftOut} privacy={false} />);
    expect(screen.getByText(/₹39\.78 per unit/)).toBeTruthy();
    expect(screen.getByText(/₹0\.01/)).toBeTruthy();
    expect(screen.getByText(/₹1000\.00/)).toBeTruthy();
  });
});
