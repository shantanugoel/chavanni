import { describe, expect, it } from "vitest";
import { maskInrText } from "./privacy";

describe("maskInrText", () => {
  it("masks every rupee amount in free text with a fixed-width placeholder", () => {
    const text =
      "Even one unit would add a gain of ₹39.78 (₹39.78 per unit), more than the ₹1000.00 tax-free room left. Minimum ₹0.01 and ₹1,23,456.78.";
    expect(maskInrText(text)).toBe(
      "Even one unit would add a gain of ₹•••• (₹•••• per unit), more than the ₹•••• tax-free room left. Minimum ₹•••• and ₹••••."
    );
    expect(maskInrText(text)).not.toMatch(/₹\s*[\d,]/);
  });

  it("masks compact amounts but keeps percentages", () => {
    expect(maskInrText("Gain ₹1.25 Cr over 12.5% and ₹4.21 L in ₹0.01 units")).toBe(
      "Gain ₹•••• over 12.5% and ₹•••• in ₹•••• units"
    );
  });

  it("masks dollar and ISO currency amounts in free text", () => {
    expect(
      maskInrText("Dividend of USD 10.00 ($10.00) and EUR 1,234.56 on 2025-08-15.")
    ).toBe("Dividend of USD •••• ($••••) and EUR •••• on 2025-08-15.");
  });
});
