import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Money } from "../components/money/Money";
import { changedEventFields, eventFormValues } from "./eventEdit";
import { formatFxRate, formatRateDate } from "./fx";
import { fixedDepositCurrencyFields, manualFieldPlan } from "./manualEntry";
import { maskInrText } from "./privacy";

describe("foreign currency formatting", () => {
  it.each([
    ["USD", "$1,000,000.00"],
    ["AUD", "A$1,000,000.00"],
    ["CAD", "C$1,000,000.00"],
    ["SGD", "S$1,000,000.00"],
    ["AED", "AED 1,000,000.00"],
    ["JPY", "¥1,000,000"],
    ["KWD", "KWD 1,000,000.000"],
  ])("writes %s with its symbol, decimals and international grouping", (code, text) => {
    render(<Money value="1000000" currency={code} privacy={false} decimals={2} />);
    expect(screen.getByText(text)).toBeTruthy();
  });

  it("compacts foreign amounts without lakh or crore, and hides them in privacy mode", () => {
    const { rerender } = render(<Money value="12500000" currency="EUR" privacy={false} compact />);
    expect(screen.getByText("€12.50M")).toBeTruthy();
    rerender(<Money value="12500000" currency="AED" privacy />);
    expect(screen.getByLabelText("amount hidden").textContent).toBe("AED •••••");
    expect(maskInrText("Paid $1,000.50 and AED 20 (₹83)")).toBe("Paid $•••• and AED •••• (₹••••)");
  });

  it("writes a rate and its date", () => {
    expect(formatFxRate("92.8")).toBe("₹92.80");
    expect(formatFxRate("0.59231")).toBe("₹0.5923");
    expect(formatRateDate([2026, "12", 22].join("-"))).toBe("22 Dec 2026");
  });
});

describe("foreign deposit payloads", () => {
  it("labels amounts in the deposit's currency and sends currency fields for deposits only", () => {
    expect(manualFieldPlan("fixed_deposit", "CONTRIBUTION", "USD").amountLabel).toBe(
      "Principal deposited (USD)"
    );
    expect(fixedDepositCurrencyFields("ppf", "INTEREST", "USD", "83")).toEqual({});
    expect(fixedDepositCurrencyFields("fixed_deposit", "CONTRIBUTION", "USD", "83")).toEqual({
      fd_currency: "USD",
    });
    expect(fixedDepositCurrencyFields("fixed_deposit", "INTEREST", "USD", " 83.5 ")).toEqual({
      fd_currency: "USD",
      tt_buy_rate: "83.5",
    });
    expect(fixedDepositCurrencyFields("fixed_deposit", "INTEREST", "INR", "83")).toEqual({
      fd_currency: "INR",
    });
  });

  it("sends the bank rate only when it changes, and a blank to clear it", () => {
    const original = eventFormValues({
      event_type: "INTEREST",
      trade_date: [2026, "06", 10].join("-"),
      quantity: "1",
      price: "1",
      amount: "100",
      fees: "0",
      tt_buy_rate: "83.5",
    });
    expect(changedEventFields(original, { ...original, tt_buy_rate: "83.50" })).toEqual({});
    expect(changedEventFields(original, { ...original, tt_buy_rate: "" })).toEqual({
      tt_buy_rate: "",
    });
    expect(
      changedEventFields(original, { ...original, event_type: "WITHDRAWAL", tt_buy_rate: "84" })
    ).toEqual({ event_type: "WITHDRAWAL" });
  });
});
