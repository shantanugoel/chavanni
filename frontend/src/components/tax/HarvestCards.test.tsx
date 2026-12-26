import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { components } from "../../api/schema";
import { HarvestLeftOutCard, HarvestSuggestionCard } from "./HarvestCards";

type HarvestLeftOutDto = components["schemas"]["HarvestLeftOutDto"];
type HarvestSuggestionDto = components["schemas"]["HarvestSuggestionDto"];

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

const lossSuggestion: HarvestSuggestionDto = {
  account_id: 1,
  account_label: "Zerodha · ZRD-01",
  instrument_id: 3,
  instrument_name: "Infosys Ltd",
  isin: "INE009A01021",
  kind: "equity",
  scheme_basis: "equity_oriented",
  scheme_basis_source: "kind",
  sale_date: "2026-12-27",
  price: "1000.00",
  price_date: "2026-12-27",
  sale_amount: "10000.00",
  units: "10",
  short_term_gain: "0.00",
  long_term_gain: "-34564.87",
  total_gain: "-34564.87",
  bonus_stripping_adjustment: "0.00",
  warnings: [
    {
      code: "uses_tax_free_room",
      message:
        "This loss also reduces the tax-free room left for long-term equity gains by ₹34,564.87 (from ₹35,000.00 to ₹435.13).",
    },
  ],
  quality: { state: "exact", label: "Exact", note: null, link_path: null, reasons: [] },
};

describe("HarvestSuggestionCard privacy", () => {
  it("masks every amount in a warning when privacy mode is on and keeps the explanation", () => {
    render(<HarvestSuggestionCard c={lossSuggestion} privacy />);
    expect(screen.getByRole("listitem").textContent).toBe(
      "This loss also reduces the tax-free room left for long-term equity gains by ₹•••• (from ₹•••• to ₹••••)."
    );
  });

  it("shows the warning's amounts when privacy mode is off", () => {
    render(<HarvestSuggestionCard c={lossSuggestion} privacy={false} />);
    expect(screen.getByRole("listitem").textContent).toBe(lossSuggestion.warnings[0].message);
  });
});
