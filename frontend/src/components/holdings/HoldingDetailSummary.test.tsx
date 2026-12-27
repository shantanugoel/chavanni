// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import { HoldingDetailSummary } from "./HoldingDetailSummary";

type Detail = components["schemas"]["HoldingDetailResponse"];

function detail(qualityNote: string | null): Detail {
  return {
    holding: {
      instrument_id: 1,
      isin: null,
      ticker: null,
      name: "Public Provident Fund",
      kind: "ppf",
      bucket: "fixed_income",
      units: "1",
      avg_cost: "100",
      cost_basis: "100",
      market_value: "150",
      unrealized_gain: "50",
      unrealized_gain_pct: "50",
      xirr_pct: null,
      xirr_annualised: true,
      xirr_note: null,
      quality_note: qualityNote,
      quality: { state: "exact", label: "Exact", reasons: [] },
    },
    lots: [],
    events: [],
    price_history: [],
    corporate_actions: [],
    pending_bonus: [],
    bonus_credit_prefills: [],
    bonus_credit_notes: [],
    fmv_2018_01_31: null,
    fmv_2018_source_label: null,
    fmv_2018_entered_by_user: false,
    fmv_2018_applicable: false,
    fmv_2018_split: null,
  } as unknown as Detail;
}

describe("HoldingDetailSummary", () => {
  it("shows the note about two stated balances of one day", () => {
    const note =
      "Stated balances on 2025-03-31: 250 (last entered or imported) counts; 200 is ignored.";
    render(
      <HoldingDetailSummary
        detail={detail(note)}
        privacy={false}
        isSoldOut={false}
        unmatchedSales={[]}
        fmvMissingDetail={false}
        taxClassRef={{ current: null }}
        fmvRef={{ current: null }}
        fmvEditSignal={0}
        onSgbDetailsChanged={vi.fn(async () => {})}
        onTaxClassChanged={vi.fn(async () => {})}
        onFmvChanged={vi.fn(async () => {})}
        onQuickAddTransaction={vi.fn()}
      />
    );
    expect(screen.getByRole("note").textContent).toContain(note);
    expect(screen.queryByTestId("foreign-price-summary")).toBeNull();
    expect(screen.queryByTestId("foreign-gain-split")).toBeNull();
  });

  it("masks amounts in the holding's notes when privacy mode is on", () => {
    const base = detail(
      "Stated balances on 2025-03-31: ₹5,25,000.00 (last entered or imported) counts; ₹4,00,000.00 is ignored."
    );
    const { container } = render(
      <HoldingDetailSummary
        detail={{
          ...base,
          holding: {
            ...base.holding,
            bonus_stripping_adjustment: "10000",
            bonus_stripping_note: "Not verified: cost includes ₹10,000.00 added by the rule.",
          },
        }}
        privacy
        isSoldOut={false}
        unmatchedSales={[]}
        fmvMissingDetail={false}
        taxClassRef={{ current: null }}
        fmvRef={{ current: null }}
        fmvEditSignal={0}
        onSgbDetailsChanged={vi.fn(async () => {})}
        onTaxClassChanged={vi.fn(async () => {})}
        onFmvChanged={vi.fn(async () => {})}
        onQuickAddTransaction={vi.fn()}
      />
    );
    const text = container.textContent ?? "";
    expect(text).toContain("₹•••• (last entered or imported) counts; ₹•••• is ignored.");
    expect(text).toContain("cost includes ₹•••• added by the rule.");
    expect(text).not.toMatch(/5,25,000|4,00,000|10,000/);
  });

  it("shows dollar figures, FX/price dates, gain split, and masks them in privacy mode", () => {
    const usdDetail = {
      ...detail(null),
      holding: {
        ...detail(null).holding,
        instrument_id: 42,
        isin: "US0378331005",
        ticker: "AAPL",
        name: "Apple Inc",
        kind: "equity",
        bucket: "equity",
        currency: "USD",
        units: "10.0000",
        avg_cost: "15000.00",
        cost_basis: "150000.00",
        latest_price: "20000.00",
        price_date: "2026-06-15",
        price_source: "yahoo_us",
        fx_rate: "86.0000",
        fx_rate_date: "2026-06-15",
        market_value: "200000.00",
        day_change: "2500.00",
        day_change_pct: "1.3",
        unrealized_gain: "50000.00",
        unrealized_gain_pct: "33.3",
        native_avg_cost: "180.00",
        native_cost_basis: "1800.00",
        native_latest_price: "232.56",
        native_market_value: "2325.58",
        native_day_change: "25.00",
        native_day_change_pct: "1.1",
        native_unrealized_gain: "525.58",
        native_unrealized_gain_pct: "29.2",
        share_gain_inr: "45200.00",
        fx_gain_inr: "4800.00",
      },
    } as unknown as Detail;

    const { container, rerender } = render(
      <HoldingDetailSummary
        detail={usdDetail}
        privacy={false}
        isSoldOut={false}
        unmatchedSales={[]}
        fmvMissingDetail={false}
        taxClassRef={{ current: null }}
        fmvRef={{ current: null }}
        fmvEditSignal={0}
        onSgbDetailsChanged={vi.fn(async () => {})}
        onTaxClassChanged={vi.fn(async () => {})}
        onFmvChanged={vi.fn(async () => {})}
        onQuickAddTransaction={vi.fn()}
      />
    );
    const text = container.textContent ?? "";
    expect(text).toContain("$2,325.58");
    expect(text).toContain("$1,800.00");
    expect(text).toContain("$232.56");
    expect(text).toContain("2026-06-15");
    expect(text).toContain("Share price:");
    expect(text).toContain("Rupee (FX):");
    expect(text).toContain("45,200.00");
    expect(text).toContain("4,800.00");

    rerender(
      <HoldingDetailSummary
        detail={usdDetail}
        privacy={true}
        isSoldOut={false}
        unmatchedSales={[]}
        fmvMissingDetail={false}
        taxClassRef={{ current: null }}
        fmvRef={{ current: null }}
        fmvEditSignal={0}
        onSgbDetailsChanged={vi.fn(async () => {})}
        onTaxClassChanged={vi.fn(async () => {})}
        onFmvChanged={vi.fn(async () => {})}
        onQuickAddTransaction={vi.fn()}
      />
    );
    const masked = container.textContent ?? "";
    expect(masked).not.toContain("2,325.58");
    expect(masked).not.toContain("232.56");
    expect(masked).not.toContain("45,200");
    expect(masked).toContain("$ •••••");
  });

  it("shows manual price controls for a typed INR price and defaults stale feed fixes to today with blank price", () => {
    const manualInr = {
      ...detail(null),
      holding: {
        ...detail(null).holding,
        instrument_id: 7,
        kind: "equity",
        takes_manual_price: true,
        currency: "INR",
        latest_price: "155.25",
        price_date: "2026-06-15",
        price_source: "manual",
      },
    } as unknown as Detail;
    const { rerender } = render(
      <HoldingDetailSummary
        detail={manualInr}
        privacy={false}
        isSoldOut={false}
        unmatchedSales={[]}
        fmvMissingDetail={false}
        taxClassRef={{ current: null }}
        fmvRef={{ current: null }}
        fmvEditSignal={0}
        onSgbDetailsChanged={vi.fn(async () => {})}
        onTaxClassChanged={vi.fn(async () => {})}
        onFmvChanged={vi.fn(async () => {})}
        onQuickAddTransaction={vi.fn()}
      />
    );
    expect(screen.getByTestId("manual-price-panel")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Remove typed price" })).toBeTruthy();

    // Opening fix=price on a stale feed price defaults to today with an empty price input.
    const staleFeed = {
      ...detail(null),
      holding: {
        ...detail(null).holding,
        instrument_id: 8,
        kind: "equity",
        takes_manual_price: true,
        currency: "USD",
        latest_price: "12000.00",
        native_latest_price: "140.00",
        price_date: "2025-01-10",
        price_source: "yahoo_us",
      },
    } as unknown as Detail;
    rerender(
      <HoldingDetailSummary
        detail={staleFeed}
        privacy={false}
        isSoldOut={false}
        unmatchedSales={[]}
        fmvMissingDetail={false}
        taxClassRef={{ current: null }}
        fmvRef={{ current: null }}
        fmvEditSignal={0}
        priceEditSignal={1}
        onSgbDetailsChanged={vi.fn(async () => {})}
        onTaxClassChanged={vi.fn(async () => {})}
        onFmvChanged={vi.fn(async () => {})}
        onQuickAddTransaction={vi.fn()}
      />
    );
    expect((screen.getByLabelText("Price date") as HTMLInputElement).value).not.toBe("2025-01-10");
    expect((screen.getByLabelText("Closing price ($)") as HTMLInputElement).value).toBe("");
  });

  it("offers Set price for a held holding with no price of a kind that takes one", () => {
    const panel = (holding: Record<string, unknown>) => (
      <HoldingDetailSummary
        detail={
          {
            ...detail(null),
            holding: {
              ...detail(null).holding,
              kind: "equity",
              market_value: null,
              takes_manual_price: true,
              ...holding,
            },
          } as unknown as Detail
        }
        privacy={false}
        isSoldOut={false}
        unmatchedSales={[]}
        fmvMissingDetail={false}
        taxClassRef={{ current: null }}
        fmvRef={{ current: null }}
        fmvEditSignal={0}
        onSgbDetailsChanged={vi.fn(async () => {})}
        onTaxClassChanged={vi.fn(async () => {})}
        onFmvChanged={vi.fn(async () => {})}
        onQuickAddTransaction={vi.fn()}
      />
    );
    const setPrice = () => screen.queryByRole("button", { name: "Set price" });

    const { rerender } = render(panel({ currency: "INR" }));
    expect(screen.getByText("No price stored")).toBeTruthy();
    fireEvent.click(setPrice()!);
    expect(screen.getByLabelText("Closing price (₹)")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

    // With only the exchange rate missing there is a price, which can still be corrected.
    rerender(panel({ instrument_id: 2, currency: "USD", fx_missing_date: "2025-01-10" }));
    expect(setPrice()).toBeNull();
    expect(screen.getByRole("button", { name: "Enter price by hand" })).toBeTruthy();
    rerender(panel({ instrument_id: 3, currency: "USD" }));
    expect(setPrice()).toBeTruthy();
    rerender(panel({ instrument_id: 4, currency: "INR", takes_manual_price: false }));
    expect(setPrice()).toBeNull();
    rerender(panel({ instrument_id: 5, currency: "INR", units: "0.0000" }));
    expect(setPrice()).toBeNull();
  });

  it("saves whether a foreign holding is a company share, and asks nothing for others", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response("[]", { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const changed = vi.fn(async () => {});
    const summary = (foreign_company_share?: string) => (
      <HoldingDetailSummary
        detail={{ ...detail(null), foreign_company_share } as Detail}
        privacy={false}
        isSoldOut={false}
        unmatchedSales={[]}
        fmvMissingDetail={false}
        taxClassRef={{ current: null }}
        fmvRef={{ current: null }}
        fmvEditSignal={0}
        onSgbDetailsChanged={vi.fn(async () => {})}
        onTaxClassChanged={changed}
        onFmvChanged={vi.fn(async () => {})}
        onQuickAddTransaction={vi.fn()}
      />
    );
    try {
      const { rerender } = render(summary());
      expect(screen.queryByText("Company share, or ETF or fund?")).toBeNull();
      rerender(summary("unknown"));
      const fund = screen.getByRole("button", { name: "ETF or fund" });
      expect(fund.getAttribute("aria-pressed")).toBe("false");
      fireEvent.click(fund);
      await waitFor(() => expect(changed).toHaveBeenCalledTimes(1));
      const [url, init] = fetchMock.mock.calls[0];
      expect(url).toBe("/api/instruments/company-share/batch");
      expect(init.method).toBe("PUT");
      expect(JSON.parse(init.body)).toEqual({ answers: [{ instrument_id: 1, company_share: false }] });
      rerender(summary("fund"));
      expect(
        screen.getByRole("button", { name: "ETF or fund" }).getAttribute("aria-pressed")
      ).toBe("true");
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("HoldingDetailSummary with a price but no exchange rate", () => {
  it("shows the saved price and says which rate is missing", () => {
    const base = detail(null);
    render(
      <HoldingDetailSummary
        detail={{
          ...base,
          holding: {
            ...base.holding,
            kind: "equity",
            currency: "USD",
            price_date: null,
            market_value: null,
            native_latest_price: "80.00",
            fx_missing_date: "2019-07-01",
          },
        }}
        privacy={false}
        isSoldOut={false}
        unmatchedSales={[]}
        fmvMissingDetail={false}
        taxClassRef={{ current: null }}
        fmvRef={{ current: null }}
        fmvEditSignal={0}
        onSgbDetailsChanged={vi.fn(async () => {})}
        onTaxClassChanged={vi.fn(async () => {})}
        onFmvChanged={vi.fn(async () => {})}
        onQuickAddTransaction={vi.fn()}
      />
    );
    const panel = screen.getByTestId("foreign-price-summary");
    expect(panel.textContent).toContain("$80.00");
    expect(panel.textContent).toContain("No USD exchange rate for 2019-07-01");
    expect(panel.textContent).not.toContain("No price stored");
  });
});
