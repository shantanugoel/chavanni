import { describe, expect, it } from "vitest";
import { holdingTotals } from "./holdingsTotals";
import {
  hasQualityBadge,
  maskQualityText,
  qualityExplanation,
} from "./quality";

describe("holdingTotals with unknown values", () => {
  it("leaves unknown-cost holdings out of invested and gain but reports their market value", () => {
    expect(
      holdingTotals([
        { cost_basis: "1000.00", market_value: "1200.00" },
        { cost_basis: null, market_value: "800.00" },
        { cost_basis: null, market_value: null },
      ])
    ).toEqual({
      netWorth: 2000,
      invested: 1000,
      gain: 200,
      gainPct: 20,
      costUnknownCount: 1,
      costUnknownValue: 800,
      unpricedCount: 1,
    });
  });

  it("counts a holding without a price only as unpriced, whatever its cost", () => {
    expect(
      holdingTotals([
        { cost_basis: "1000.00", market_value: "1200.00" },
        { cost_basis: "500.00", market_value: null },
      ])
    ).toEqual({
      netWorth: 1200,
      invested: 1000,
      gain: 200,
      gainPct: 20,
      costUnknownCount: 0,
      costUnknownValue: null,
      unpricedCount: 1,
    });
  });

  it("shows unknown instead of zero when nothing is priced, and zero for an empty scope", () => {
    expect(holdingTotals([{ cost_basis: null, market_value: null }])).toEqual({
      netWorth: null,
      invested: null,
      gain: null,
      gainPct: null,
      costUnknownCount: 0,
      costUnknownValue: null,
      unpricedCount: 1,
    });
    expect(holdingTotals([])).toEqual({
      netWorth: 0,
      invested: 0,
      gain: null,
      gainPct: null,
      costUnknownCount: 0,
      costUnknownValue: null,
      unpricedCount: 0,
    });
  });

  it("uses the tax cost and unrealized gain when the API supplies them", () => {
    expect(
      holdingTotals([
        {
          cost_basis: "1000.00",
          market_value: "1300.00",
          tax_cost_basis: "1200.00",
          unrealized_gain: "100.00",
        },
      ])
    ).toMatchObject({
      netWorth: 1300,
      invested: 1000,
      gain: 100,
      gainPct: 100 / 1200 * 100,
    });
  });
});

describe("quality wording helpers", () => {
  const quality = {
    state: "incomplete",
    label: "Incomplete",
    note: "Cost unknown: 1 item, affected value ₹391,600.00.",
    reasons: [
      {
        label: "Cost unknown",
        note: "The statement lists units without cost. Affected value ₹391,600.00.",
      },
    ],
  };

  it("hides rupee amounts in privacy mode and keeps every reason in the explanation", () => {
    expect(maskQualityText("affected value ₹391,600.00", true)).toBe("affected value ₹••••");
    expect(maskQualityText("affected value ₹391,600.00", false)).toBe(
      "affected value ₹391,600.00"
    );
    expect(qualityExplanation(quality, false)).toBe(
      "Cost unknown: The statement lists units without cost. Affected value ₹391,600.00."
    );
    expect(qualityExplanation(quality, true)).not.toContain("391,600");
    expect(qualityExplanation(quality, true)).toContain("₹••••");
    expect(maskQualityText("Dividend of USD 25.50 on 2025-08-15.", true)).toBe(
      "Dividend of USD •••• on 2025-08-15."
    );
  });

  it("shows a badge only when the figure is not exact and has reasons", () => {
    expect(hasQualityBadge(quality)).toBe(true);
    expect(hasQualityBadge({ ...quality, state: "exact" })).toBe(false);
    expect(hasQualityBadge({ ...quality, reasons: [] })).toBe(false);
    expect(hasQualityBadge(null)).toBe(false);
  });
});
