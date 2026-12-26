import { describe, expect, it } from "vitest";
import {
  changedEventFields,
  derivedPriceHint,
  editEventChanges,
  eventEditHint,
  eventEditSavedMessage,
  eventFormValues,
  rupeesInput,
} from "./eventEdit";

describe("rupeesInput", () => {
  it("normalizes Indian/Western grouping and rupee prefixes, leaving invalid inputs raw for API errors", () => {
    expect(rupeesInput("1,20,000.50")).toBe("120000.50");
    expect(rupeesInput("₹ 1,20,000.50")).toBe("120000.50");
    expect(rupeesInput(" ₹120000.50 ")).toBe("120000.50");
    expect(rupeesInput("120000.50")).toBe("120000.50");
    expect(rupeesInput("120,000.50")).toBe("120000.50");
    for (const raw of ["NaN", "nan", "Infinity", "-Infinity", "-5", "1e5", "1E+5", "12,34", "abc", "", "₹"]) {
      expect(rupeesInput(raw)).toBe(raw.trim().replace(/^₹\s*/, ""));
    }
  });
});

describe("changedEventFields, eventEditHint, and editEventChanges", () => {
  const lt = eventFormValues({
    event_type: "BUY",
    trade_date: "2025-01-10",
    quantity: "300.0000",
    price: "2790.00",
    amount: "837000.00",
    fees: "418.00",
  });

  it("sends only numerically changed fields and previews derived price or amount", () => {
    expect(changedEventFields(lt, lt)).toEqual({});
    expect(changedEventFields(lt, { ...lt, price: "2790.0000" })).toEqual({});
    expect(changedEventFields(lt, { ...lt, amount: "837000.000000000" })).toEqual({});
    expect(changedEventFields(lt, { ...lt, amount: "837000.000000001" })).toEqual({
      amount: "837000.000000001",
    });
    expect(changedEventFields(lt, { ...lt, quantity: "150" })).toEqual({ quantity: "150" });

    expect(eventEditHint(lt, { ...lt, quantity: "150" })).toBe("Price will become ₹5,580.00");
    expect(eventEditHint(lt, { ...lt, price: "3000" })).toBe("Amount will become ₹9,00,000.00");
    expect(eventEditHint(lt, { ...lt, quantity: "100", price: "3000" })).toBe(
      "Amount will become ₹3,00,000.00"
    );
    expect(eventEditHint(lt, lt)).toBeNull();
    expect(derivedPriceHint("1,20,000", "10")).toBe("Price will become ₹12,000.00");
    expect(derivedPriceHint("1e5", "10")).toBeNull();
    expect(derivedPriceHint("1000", "0")).toBeNull();
    expect(eventEditSavedMessage(lt, lt, 7, "Larsen & Toubro Ltd")).toBe("No changes");
    expect(eventEditSavedMessage(lt, { ...lt, fees: "10" }, 7, "Larsen & Toubro Ltd")).toBe(
      "Updated transaction #7 (Larsen & Toubro Ltd)."
    );
  });

  it("keeps the employer's rupee value on a purchase but not on a sale", () => {
    const edited = { ...lt, employer_tax_inr_per_share: "8620" };
    expect(editEventChanges(lt, edited).employer_tax_inr_per_share).toBe("8620");
    expect(
      editEventChanges(
        { ...lt, event_type: "SELL" },
        { ...edited, event_type: "SELL" }
      ).employer_tax_inr_per_share
    ).toBeUndefined();
  });

  it("matches API decimal, tolerance, bound, and error ordering rules", () => {
    expect(eventEditHint(lt, { ...lt, amount: "1,20,000" })).toBe(
      "Write the amount without commas, e.g. 120000.50."
    );
    expect(eventEditHint(lt, { ...lt, price: "1e5" })).toBe(
      "Write the price in plain decimal notation, e.g. 120000.50, not an exponent."
    );
    expect(eventEditHint(lt, { ...lt, quantity: "NaN" })).toBe("The quantity must be a finite number.");
    expect(eventEditHint(lt, { ...lt, amount: "1000000000000000" })).toBe(
      "The amount can have at most 15 digits before the decimal point."
    );
    expect(eventEditHint(lt, { ...lt, amount: "1.123456789" })).toBe(
      "The amount can have at most 8 decimal places."
    );
    expect(eventEditHint(lt, { ...lt, price: "1e5", amount: "1,000" })).toBe(
      "Write the amount without commas, e.g. 120000.50."
    );
    expect(eventEditHint(lt, { ...lt, quantity: "1e5", amount: "1,000" })).toBe(
      "Write the quantity in plain decimal notation, e.g. 120000.50, not an exponent."
    );

    const mismatch =
      "The amount doesn't match quantity × price. Change the quantity, price or amount so they agree.";
    expect(eventEditHint(lt, { ...lt, quantity: "10", price: "100", amount: "1000.07" })).toBe(
      mismatch
    );
    expect(eventEditHint(lt, { ...lt, quantity: "593.1520", price: "185.45", amount: "110000.00" })).toBeNull();
    expect(eventEditHint(lt, { ...lt, quantity: "3", price: "0.00", amount: "1" })).toBe(
      "The price must be greater than zero when the amount is not zero."
    );

    const cas = eventFormValues({
      event_type: "OPENING_LOT",
      trade_date: "2025-03-31",
      quantity: "3.0000",
      price: "3333.333333333333333333333333",
      amount: "10000.00",
      fees: "0.00",
    });
    expect(changedEventFields(cas, { ...cas, price: "3333.33333333333333333333333300" })).toEqual({});
    expect(eventEditHint(cas, { ...cas, price: "3333.333333333333333333333334" })).toBe(
      "The price can have at most 8 decimal places."
    );

    expect(
      eventEditHint(
        eventFormValues({
          event_type: "BUY",
          trade_date: "2017-11-20",
          quantity: "400",
          price: "975.00",
          amount: "390000.00",
          fees: "195.00",
        }),
        {
          ...eventFormValues({
            event_type: "BUY",
            trade_date: "2017-11-20",
            quantity: "400",
            price: "975.00",
            amount: "390000.00",
            fees: "195.00",
          }),
          quantity: "999999999999999",
        }
      )
    ).toBe("The price would round to zero. Increase the amount or decrease the quantity.");
  });

  it("filters hidden draft fields identically for amount-only and custom valuation events", () => {
    for (const [kind, event_type] of [
      ["epf", "CONTRIBUTION"],
      ["ppf", "OPENING_LOT"],
      ["fixed_deposit", "CONTRIBUTION"],
      ["equity", "DIVIDEND"],
      ["sgb", "INTEREST"],
    ] as const) {
      const row = eventFormValues({
        event_type,
        trade_date: "2025-04-01",
        quantity: "1",
        price: "1",
        amount: "1000",
        fees: "0",
      });
      expect(eventEditHint(row, { ...row, amount: "2500" }, kind)).toBeNull();
    }

    const customVal = eventFormValues({
      event_type: "VALUATION",
      trade_date: "2025-04-01",
      quantity: "2",
      price: "500",
      amount: "1000",
      fees: "0",
    });
    expect(editEventChanges(customVal, { ...customVal, price: "750", fees: "10" }, "custom")).toEqual({});
    expect(eventEditHint(customVal, { ...customVal, quantity: "0" }, "custom")).toContain(
      "Enter the number of units"
    );

    const epfContrib = eventFormValues({
      event_type: "CONTRIBUTION",
      trade_date: "2025-04-01",
      quantity: "1",
      price: "1",
      amount: "10000",
      fees: "0",
      employee_amount: "6000",
      employer_amount: "4000",
    });
    const switched = {
      ...epfContrib,
      event_type: "INTEREST",
      employee_amount: "not-a-number",
      employer_amount: "99999",
      taxable_corpus: "bad",
    };
    expect(editEventChanges(epfContrib, switched, "epf")).toEqual({ event_type: "INTEREST" });
    expect(eventEditHint(epfContrib, switched, "epf")).toBeNull();

    // USD hints format in dollars with Western grouping, and foreign dividend fields track cleanly.
    const usdBuy = eventFormValues({
      event_type: "BUY",
      trade_date: "2025-04-01",
      quantity: "10",
      price: "150",
      amount: "1500",
      fees: "0",
    });
    expect(eventEditHint(usdBuy, { ...usdBuy, quantity: "5" }, "equity", "USD")).toBe(
      "Price will become $300.00"
    );
    expect(derivedPriceHint("$1,500.00", "10", "USD")).toBe("Price will become $150.00");

    const usdDiv = eventFormValues({
      event_type: "DIVIDEND",
      trade_date: "2025-05-15",
      quantity: "1",
      price: "1",
      amount: "10.00",
      fees: "0",
      foreign_tax_withheld: "2.00",
      dividend_tax_date: "2025-05-15",
      dividend_tax_country: "US",
    });
    expect(
      editEventChanges(usdDiv, { ...usdDiv, foreign_tax_withheld: "2.50" }, "equity")
    ).toEqual({ foreign_tax_withheld: "2.50" });
    expect(
      editEventChanges(usdDiv, { ...usdDiv, event_type: "BUY", quantity: "1", price: "10" }, "equity")
    ).not.toHaveProperty("foreign_tax_withheld");
  });
});
