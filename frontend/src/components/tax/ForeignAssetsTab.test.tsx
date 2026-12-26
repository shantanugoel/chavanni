import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import { ForeignAssetsTab } from "./ForeignAssetsTab";

type Worksheets = components["schemas"]["ForeignWorksheetsResponse"];
type Assets = components["schemas"]["ForeignAssetsDto"];
type Figure = components["schemas"]["AssetFigureDto"];

const FY = "2025-26";
const figure = (changed: Partial<Figure> = {}): Figure => ({
  state: "known",
  amount: "0.00",
  native: "0.00",
  on: null,
  price_date: null,
  rate: null,
  rate_date: null,
  ...changed,
});

function assets(changed: Partial<Assets> = {}): Assets {
  return {
    start: "2025-01-01",
    end: "2025-12-31",
    residency: "yes",
    year_over: true,
    year_confirmed: true,
    rows: [
      {
        row_id: "1-2-None-2023-03-15",
        instrument_id: 7,
        instrument_name: "Example Inc",
        ticker: "EXMP",
        isin: null,
        isin_country: null,
        kind: "company_share",
        currency: "USD",
        acquired: "2023-03-15",
        acquired_as: "Buy",
        units_first: "10",
        units_end: "20",
        first: figure({ amount: "80000.00", native: "1000.00", on: "2023-03-15", rate: "80", rate_date: "2023-03-15" }),
        highest: figure({ state: "missing", amount: null, native: null }),
        closing: figure({ amount: "288000.00", native: "3200.00", on: "2025-12-31", rate: "90", rate_date: "2025-12-31" }),
        dividends: figure({ amount: "665.22", native: "7.39", on: "2025-12-31", rate: "90", rate_date: "2025-12-31" }),
        proceeds: figure(),
        dividend_payments: [
          { event_id: 5, date: "2025-09-15", native: "7.39", own_day_amount: "650.43", own_day_rate: "88", own_day_rate_date: "2025-09-15" },
        ],
        sale_payments: [],
        notes: [],
      },
    ],
    untied: [],
    closing_total: figure({ amount: "288000.00" }),
    dividends_total: figure({ amount: "665.22" }),
    proceeds_total: figure(),
    missing: [
      {
        kind: "price",
        instrument_id: 7,
        instrument_name: "Example Inc",
        columns: ["highest"],
        dates: ["2025-06-03"],
        what_to_do: "Get the missing prices.",
      },
    ],
    can_fetch_prices: true,
    disclaimer: "Best effort, not verified.",
    notes: ["Highest value uses daily closing prices."],
    ...changed,
  };
}

let answer: Worksheets;
const asked: { url: string; method: string; body: unknown }[] = [];
let priceMessage: string | null = null;

beforeEach(() => {
  asked.length = 0;
  priceMessage = null;
  answer = { fy: FY, assets: assets(), tax: null };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      asked.push({ url: String(url), method, body: init?.body ? JSON.parse(String(init.body)) : null });
      const body = method === "POST" ? { asked: 1, prices_saved: 1, message: priceMessage } : answer;
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    })
  );
});
afterEach(() => vi.unstubAllGlobals());

function show(onAnswer = vi.fn().mockResolvedValue(undefined), onPricesSaved = vi.fn().mockResolvedValue(undefined)) {
  const onOpenHolding = vi.fn();
  const gains = { fy: FY, foreign_tax: null } as unknown as components["schemas"]["GainsResponse"];
  render(
    <ForeignAssetsTab
      panId="p1"
      name="Asha"
      gains={gains}
      privacy={false}
      onAnswer={onAnswer}
      onOpenHolding={onOpenHolding}
      onPricesSaved={onPricesSaved}
    />
  );
  return { onAnswer, onOpenHolding, onPricesSaved };
}

describe("ForeignAssetsTab", () => {
  it("shows an unknown highest value as a dash and keeps the other figures", async () => {
    show();
    const table = await screen.findByRole("table");
    const cells = within(within(table).getAllByRole("row")[1]).getAllByRole("cell");
    expect(cells.map((c) => c.textContent).slice(1, 6)).toEqual([
      "₹80,000.00",
      "—",
      "₹2,88,000.00",
      "₹665.22",
      "₹0.00",
    ]);
    expect(screen.getByText(/1 January to 31 December 2025, for the FY 2025-26 return/)).toBeTruthy();
  });

  it("shows a row's note without opening its details", async () => {
    const note = "A later rate can make another value larger.";
    const [row] = assets().rows;
    answer = { fy: FY, assets: assets({ rows: [{ ...row, notes: [note] }] }), tax: null };
    show();
    expect(within(await screen.findByRole("table")).getByText(note)).toBeTruthy();
  });

  it("gives each payment at its own day's rate only in the details", async () => {
    show();
    const table = await screen.findByRole("table");
    expect(screen.queryByText(/650\.43/)).toBeNull();
    await userEvent.click(within(table).getByRole("button", { name: /^Details for Example Inc/ }));
    expect(within(table).getByText("₹650.43")).toBeTruthy();
    expect(table.textContent).toContain("₹88 per USD");
  });

  it("asks for residency with no figures, and says it doesn't apply after a no", async () => {
    answer = { fy: FY, assets: assets({
        residency: "unknown",
        rows: [],
        missing: [],
        closing_total: null,
        dividends_total: null,
        proceeds_total: null,
      }), tax: null };
    const { onAnswer } = show();
    await userEvent.click(await screen.findByRole("button", { name: "Yes" }));
    expect(onAnswer).toHaveBeenCalledWith(true);
    expect(screen.queryByText(/table A3/)).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("asks for missing vests in a year with nothing recorded, instead of saying nothing was held", async () => {
    const missing = assets().missing.slice(0, 1);
    answer = {
      fy: FY,
      assets: assets({ rows: [], untied: [], missing, closing_total: figure({ state: "missing", amount: null }) }),
      tax: null,
    };
    show();
    expect(await screen.findByRole("region", { name: "Missing for Schedule FA" })).toBeTruthy();
    expect(screen.queryByText(/No foreign shares held/)).toBeNull();
  });

  it("says figures aren't due yet before 31 December, not that they are missing", async () => {
    const waiting = figure({ state: "not_due", amount: null, native: null });
    const [row] = assets().rows;
    answer = {
      fy: FY,
      assets: assets({
        year_over: false,
        missing: [],
        rows: [{ ...row, highest: waiting, closing: waiting }],
        closing_total: waiting,
      }),
      tax: null,
    };
    show();
    const table = await screen.findByRole("table");
    expect(within(table).getAllByText("Not due yet")).toHaveLength(3);
    expect(screen.getByText(/2025 isn't over/)).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Missing for Schedule FA" })).toBeNull();
  });

  it("asks for missing prices once, says why it couldn't, and opens the holding", async () => {
    priceMessage = "Per-holding lookups are off.";
    const { onOpenHolding, onPricesSaved } = show();
    const missing = await screen.findByRole("region", { name: "Missing for Schedule FA" });
    expect(missing.textContent).toContain("2025-06-03");
    await userEvent.click(within(missing).getByRole("button", { name: "Get missing prices" }));
    expect(await screen.findByText("Per-holding lookups are off.")).toBeTruthy();
    const posts = asked.filter((a) => a.method === "POST");
    expect(posts).toHaveLength(1);
    expect(posts[0].body).toEqual({ fy: FY, pan_id: "p1" });
    await waitFor(() => expect(onPricesSaved).toHaveBeenCalledTimes(1));
    await userEvent.click(within(missing).getByRole("button", { name: "Open holding: Example Inc" }));
    expect(onOpenHolding).toHaveBeenCalledWith(7);
  });

  it("keeps foreign tax that isn't recorded apart from a recorded nil", async () => {
    const row = { income_type: "Dividend", currency: "USD", dividends: 1, native_income: "10.00", income: "900.00" };
    answer = {
      fy: FY,
      assets: null,
      tax: {
        form: "Form 44",
        rows: [
          { ...row, country: "US", tax_status: "none", native_tax: "0.00", tax: "0.00" },
          { ...row, country: null, tax_status: "not_recorded", native_tax: null, tax: null },
        ],
        tax_total: null,
        accountant: "unknown",
        accountant_note: "Some foreign tax isn't known.",
        left_out: [],
        disclaimer: "Best effort, not verified.",
        notes: [],
      },
    };
    show();
    const section = await screen.findByRole("region", { name: "Foreign tax for Form 44" });
    expect(section.textContent).toContain("Country not recorded");
    expect(section.textContent).toContain("Not recorded. Edit the dividend to add it.");
    expect(section.textContent).toContain("Foreign tax in all: —");
    expect(section.textContent).toContain("Some foreign tax isn't known.");
  });

  it("says there were no foreign dividends only when none was left out either", async () => {
    const tax = {
      form: "Form 67",
      rows: [],
      tax_total: "0.00",
      accountant: null,
      accountant_note: null,
      left_out: [] as string[],
      disclaimer: "Best effort, not verified.",
      notes: [],
    };
    const openSection = async () => screen.findByRole("region", { name: "Foreign tax for Form 67" });
    answer = { fy: FY, assets: null, tax };
    show();
    expect((await openSection()).textContent).toContain("No foreign dividends in this year.");
    cleanup();

    const reason = "Dividend reinvest of Example Inc on 2025-06-02: add it by hand.";
    answer = { fy: FY, assets: null, tax: { ...tax, tax_total: null, left_out: [reason] } };
    show();
    const section = await openSection();
    expect(section.textContent).toContain(reason);
    expect(section.textContent).not.toContain("No foreign dividends");
  });
});
