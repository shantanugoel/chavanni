import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import { TaxIncomeView } from "../tax/TaxIncomeView";
import { FixedDepositDetails } from "./FixedDepositDetails";
import { HoldingsPositionsTab } from "./HoldingsPositionsTab";
import { ManualEventPanel } from "./ManualEventPanel";

vi.mock("../../charts/LedgerChart", () => ({ LedgerChart: () => null }));

type Schemas = components["schemas"];

const exact = { state: "exact", label: "", reasons: [] };
const deposit = (extra: Partial<Schemas["HoldingDto"]> = {}) =>
  ({
    instrument_id: 7,
    name: "Made Up RFC Deposit",
    kind: "fixed_deposit",
    units: "10000",
    cost_basis: "900000",
    market_value: "928000",
    unrealized_gain: "28000",
    quality: exact,
    native_currency: "USD",
    native_balance: "10000",
    fx_rate: "92.8",
    fx_rate_date: [2026, "12", 22].join("-"),
    fx_rate_source: "ECB",
    fx_interest_gain: "9000",
    fx_currency_gain: "19000",
    ...extra,
  }) as unknown as Schemas["HoldingDto"];

const list = (holding: Schemas["HoldingDto"], privacy = false) => (
  <HoldingsPositionsTab
    holdings={[holding]}
    unmatchedSales={[]}
    privacy={privacy}
    onSelectInstrument={vi.fn()}
    posFilter="all"
    onPosFilter={vi.fn()}
  />
);

describe("RFC deposit in the holdings list", () => {
  it("shows the balance, latest rate, source and date, keeping the rate in privacy mode", () => {
    const { container, rerender } = render(list(deposit()));
    expect(container.textContent).toContain("RFC deposit · USD");
    expect(container.textContent).toContain("$10,000.00 × ₹92.80");
    expect(container.textContent).toContain("ECB, 22 Dec 2026");
    rerender(list(deposit(), true));
    expect(container.textContent).not.toContain("10,000.00");
    expect(container.textContent).toContain("× ₹92.80");
    expect(container.textContent).toContain("ECB, 22 Dec 2026");
  });

  it("says when there is no rate yet", () => {
    const { container } = render(
      list(deposit({ market_value: null, unrealized_gain: null, fx_rate: null }))
    );
    expect(container.textContent).toContain("No USD rate yet");
  });
});

describe("RFC deposit details", () => {
  it("shows native amounts, the INR value, the rate and the gain split", () => {
    const fd = {
      account_id: 1,
      account_label: "Example Bank",
      tracking: "events",
      currency: "USD",
      principal: "9900",
      interest_credited: "100",
      withdrawals: "0",
      balance: "10000",
      balance_inr: "928000",
    } as unknown as Schemas["FixedDepositDto"];
    render(
      <FixedDepositDetails
        deposit={fd}
        holding={deposit()}
        instrumentId={7}
        privacy={false}
        canAdd
        onAdd={vi.fn()}
        onChanged={vi.fn()}
      />
    );
    const region = screen.getByRole("region", { name: /Fixed deposit details/ });
    for (const text of [
      "$9,900.00",
      "₹9,28,000.00",
      "1 USD = ₹92.80",
      "ECB, 22 Dec 2026",
      "Currency movement",
      "+₹19,000.00",
    ]) {
      expect(region.textContent).toContain(text);
    }
  });
});

describe("RFC deposit manual entry", () => {
  it("sends the currency, and the bank rate for interest", async () => {
    const onAdd = vi.fn(async (_payload: Record<string, string | boolean>) => undefined);
    render(
      <ManualEventPanel
        open
        pans={[{ pan: "ABCDE1234F", pan_id: "p1", label: "Primary" } as unknown as Schemas["PanDto"]]}
        onClose={vi.fn()}
        onAddManualEvent={onAdd}
      />
    );
    fireEvent.change(screen.getByLabelText("Asset kind"), { target: { value: "fixed_deposit" } });
    fireEvent.change(screen.getByLabelText("Currency"), { target: { value: "USD" } });
    fireEvent.change(screen.getByLabelText("Event type"), { target: { value: "INTEREST" } });
    fireEvent.change(screen.getByLabelText("Instrument name"), { target: { value: "Made Up FD" } });
    fireEvent.change(screen.getByLabelText("Interest credited to the deposit (USD)"), {
      target: { value: "100" },
    });
    fireEvent.change(screen.getByLabelText("Bank's INR rate for tax (optional)"), {
      target: { value: "83.5" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAdd).toHaveBeenCalled());
    expect(onAdd.mock.calls[0][0]).toMatchObject({ fd_currency: "USD", tt_buy_rate: "83.5" });
  });
});

describe("income with a foreign amount and no rate", () => {
  it("shows Unknown in rupees with the native amount", () => {
    const income = {
      fy: [2026, 27].join("-"),
      quality: exact,
      monthly_series: [],
      by_instrument: [],
      rule_notes: [],
      dividend_quarters: [],
      events: [
        {
          event_id: 1,
          trade_date: [2026, "06", 10].join("-"),
          instrument_name: "Made Up RFC Deposit",
          event_type: "INTEREST",
          amount: null,
          taxable_amount: null,
          exempt_amount: "0",
          native_currency: "USD",
          native_amount: "100",
          fx_rate: null,
          tax_bucket: "other_interest",
          quality: exact,
        },
      ],
    } as unknown as Schemas["IncomeResponse"];
    const { container } = render(
      <TaxIncomeView
        income={income}
        privacy={false}
        themeKey="light"
        expandedIncomeKey={null}
        setExpandedIncomeKey={vi.fn()}
      />
    );
    expect(screen.getByText("Unknown", { selector: "span" })).toBeTruthy();
    expect(container.textContent).toContain("$100.00");
    expect(container.textContent).toContain("No USD rate");
  });
});
