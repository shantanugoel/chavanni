import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ExchangeRatesCard } from "./ExchangeRatesCard";

const mockApiJson = vi.fn();

vi.mock("../../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../../lib/api")>("../../lib/api");
  return {
    ...actual,
    apiJson: (...args: unknown[]) => mockApiJson(...args),
  };
});

describe("ExchangeRatesCard (#328)", () => {
  beforeEach(() => {
    mockApiJson.mockReset();
  });

  it("displays carried-back SBI rate, missing dash action, and saves/removes a manual rate as string", async () => {
    let manualRates: Array<{
      base: string;
      quote: string;
      as_of: string;
      source: string;
      source_label: string;
      rate: string;
      source_ref: string | null;
    }> = [];

    mockApiJson.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url.startsWith("/api/fx-rates?")) {
        const params = new URLSearchParams(url.split("?")[1]);
        const asOf = params.get("as_of") || "2024-01-15";
        if (asOf === "2020-05-31") {
          const override = manualRates.find((r) => r.as_of === "2020-05-31");
          return {
            base: "USD",
            quote: "INR",
            feed_enabled: true,
            has_foreign_trades: true,
            bundled_first_date: "2020-01-06",
            bundled_last_date: "2026-12-23",
            bundled_days: 1650,
            saved_sbi_days: 0,
            saved_sbi_last_date: null,
            lookup: override
              ? {
                  base: "USD",
                  quote: "INR",
                  requested_date: "2020-05-31",
                  found: true,
                  as_of: "2020-05-31",
                  rate: override.rate,
                  source: "manual",
                  source_label: "Entered by you",
                  source_ref: null,
                  carried_back_days: 0,
                }
              : {
                  base: "USD",
                  quote: "INR",
                  requested_date: "2020-05-31",
                  found: false,
                  as_of: null,
                  rate: null,
                  source: null,
                  source_label: null,
                  source_ref: null,
                  carried_back_days: null,
                },
            manual_rates: manualRates,
            recent_rates: [],
          };
        }
        return {
          base: "USD",
          quote: "INR",
          feed_enabled: true,
          has_foreign_trades: false,
          bundled_first_date: "2020-01-06",
          bundled_last_date: "2026-12-23",
          bundled_days: 1650,
          saved_sbi_days: 0,
          saved_sbi_last_date: null,
          lookup: {
            base: "USD",
            quote: "INR",
            requested_date: asOf,
            found: true,
            as_of: "2023-12-30",
            rate: "82.78",
            source: "sbi_tt_buy_bundled",
            source_label: "SBI TT buying rate (bundled copy)",
            source_ref: "https://github.com/sahilgupta/sbi_forex_rates/blob/main/pdf_files/2023/12/2023-12-30.pdf",
            carried_back_days: 1,
          },
          manual_rates: manualRates,
          recent_rates: [],
        };
      }
      if (url === "/api/fx-rates" && init?.method === "PUT") {
        const body = JSON.parse(String(init.body));
        expect(typeof body.rate).toBe("string");
        const entry = {
          base: body.base,
          quote: "INR",
          as_of: body.as_of,
          source: "manual",
          source_label: "Entered by you",
          rate: body.rate,
          source_ref: null,
        };
        manualRates = [entry];
        return entry;
      }
      if (url === "/api/fx-rates/USD/2020-05-31" && init?.method === "DELETE") {
        manualRates = [];
        return { deleted: true };
      }
      throw new Error(`Unexpected request: ${url}`);
    });

    const onMessage = vi.fn();
    render(<ExchangeRatesCard onMessage={onMessage} />);

    // Initial lookup shows carried-back SBI rate and date used.
    expect(await screen.findByText(/1 USD = ₹82\.78/)).toBeTruthy();
    expect(screen.getByText(/carried back 1 day/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "SBI sheet" })).toBeTruthy();

    // Check gap date 2020-05-31 -> shows em-dash and "Enter rate for 2020-05-31".
    fireEvent.change(screen.getByLabelText("Check exchange rate date"), {
      target: { value: "2020-05-31" },
    });
    expect(await screen.findByRole("button", { name: /Enter rate for 2020-05-31/ })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Enter rate for 2020-05-31/ }));

    // Enter and save manual rate -> shown in manual overrides table with Remove button.
    fireEvent.change(screen.getByLabelText("Manual USD to INR rate"), {
      target: { value: "75.50" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save rate" }));
    expect(await screen.findByText("Manual rate overrides")).toBeTruthy();
    expect(screen.getByText("75.50")).toBeTruthy();

    // Remove override -> falls back to missing.
    fireEvent.click(screen.getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(screen.queryByText("Manual rate overrides")).toBeNull());
  });

  it("opens at the rate form with the asked date, ready for the rate", async () => {
    mockApiJson.mockResolvedValue({
      base: "USD", quote: "INR", feed_enabled: true, has_foreign_trades: true,
      bundled_first_date: null, bundled_last_date: null, bundled_days: 0,
      saved_sbi_days: 0, saved_sbi_last_date: null, lookup: null, manual_rates: [], recent_rates: [],
    });
    render(<ExchangeRatesCard askedDate="2018-05-15" />);
    const rate = screen.getByLabelText("Manual USD to INR rate");
    await waitFor(() => expect(document.activeElement).toBe(rate));
    expect(screen.getByLabelText("Manual exchange rate date")).toHaveProperty("value", "2018-05-15");
  });
});
