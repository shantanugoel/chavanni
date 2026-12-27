import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { components } from "../../api/schema";
import { TaxIncompleteSection } from "./TaxIncompleteSection";
import { TaxRealizedTab, realizedEmptyMessage } from "./TaxRealizedTab";

type GainsResponse = components["schemas"]["GainsResponse"];
type IncompleteRow = components["schemas"]["IncompleteGainRowDto"];

const SAMPLE_TAX_YEAR = [2025, 26].join("-");

const gains = {
  rows: [],
  incomplete_rows: [],
  speculative_rows: [],
  speculative_rows_count: 0,
  speculative_gain: "0.00",
  rows_filter: "stocks",
} as unknown as GainsResponse;

describe("TaxRealizedTab empty state", () => {
  it("names the asset type filter instead of saying there are no disposals for the PAN", () => {
    render(
      <TaxRealizedTab
        gains={gains}
        privacy={false}
        selectedFy={SAMPLE_TAX_YEAR}
        scopeName="Member 1111A"
        expandedSaleKey={null}
        rowsFiltered={true}
        expandedSpecKey={null}
        setExpandedSpecKey={() => {}}
        costEntryKey={null}
        setCostEntryKey={() => {}}
        costEntryBusy={false}
        setCostEntryBusy={() => {}}
        onEditEvent={async () => {}}
        onOpenTaxClass={() => {}}
      />
    );
    expect(
      screen.getByText(`No disposals of this asset type in FY ${SAMPLE_TAX_YEAR}.`)
    ).toBeTruthy();
    expect(screen.queryByText(/No realized disposals for/)).toBeNull();
  });

  it("says what will appear and what to do next when there are no disposals at all", () => {
    render(
      <TaxRealizedTab
        gains={{ ...gains, rows_filter: "all" } as GainsResponse}
        privacy={false}
        selectedFy={SAMPLE_TAX_YEAR}
        scopeName="Member 1111A"
        expandedSaleKey={null}
        rowsFiltered={false}
        expandedSpecKey={null}
        setExpandedSpecKey={() => {}}
        costEntryKey={null}
        setCostEntryKey={() => {}}
        costEntryBusy={false}
        setCostEntryBusy={() => {}}
        onEditEvent={async () => {}}
        onOpenTaxClass={() => {}}
      />
    );
    expect(screen.getByText(/No realized disposals/)).toBeTruthy();
    expect(screen.getByText(/Import a statement or add a sale/)).toBeTruthy();
  });
});

describe("TaxRealizedTab incomplete-only empty message", () => {
  it("does not tell the user to import or add a sale above listed unknown sales", () => {
    const message = realizedEmptyMessage({
      rowsFiltered: false,
      scopeName: "Member 1111A",
      selectedFy: SAMPLE_TAX_YEAR,
      hasIncomplete: true,
    });
    expect(message).toContain("Sales with unknown figures are listed below.");
    expect(message).not.toContain("Import a statement or add a sale");
    expect(message).not.toMatch(/^No realized disposals/);
  });
});

describe("TaxIncompleteSection", () => {
  it("points a sale held back by an earlier short sale at that sale, not at an import", () => {
    const row = {
      sell_event_id: 9,
      lot_id: 4,
      status: "needs_earlier_purchase",
      instrument_name: "ACME",
      sell_date: "2025-08-11",
      account_label: "E*TRADE",
      units: "10",
      rule_ids: [],
      assumptions: [],
      quality: { state: "incomplete", label: "Incomplete", note: "", reasons: [] },
    } as unknown as IncompleteRow;
    const show = (rows: IncompleteRow[]) => (
      <TaxIncompleteSection
        incompleteRows={rows}
        privacy={false}
        costEntryKey={null}
        setCostEntryKey={() => {}}
        costEntryBusy={false}
        setCostEntryBusy={() => {}}
        onEditEvent={async () => {}}
      />
    );
    const { rerender } = render(show([row]));
    expect(screen.getByText("Correct the earlier sale or its vests in Holdings")).toBeTruthy();
    expect(screen.queryByText(/Import the earlier statement/)).toBeNull();
    rerender(show([{ ...row, lot_id: null }]));
    expect(screen.getByText(/Import the earlier statement/)).toBeTruthy();
  });
});

describe("TaxRealizedTab privacy", () => {
  it("masks amounts in the employer value warning and the reading of an opened sale", () => {
    const row = {
      sell_event_id: 1,
      lot_id: 2,
      sell_date: "2026-11-16",
      instrument_name: "Example Inc",
      account_label: "Test Broker",
      units: "10",
      rules: [],
      assumptions: [],
      quality: { state: "exact", label: "Exact", note: null, reasons: [] },
      bonus_stripping_loss_ignored: "0.00",
      bonus_stripping_cost_adjustment: "0.00",
      bonus_stripping_unallocated_loss: "0.00",
      rule_note: "Not verified: the bonus-stripping loss of ₹10,000.00 is ignored.",
      foreign: {
        currency: "USD",
        warning:
          "The employer's value (₹1,293 per share) is below the price you paid (about ₹7,327).",
      },
    };
    const { container } = render(
      <TaxRealizedTab
        gains={{ ...gains, rows: [row] } as unknown as GainsResponse}
        privacy
        selectedFy={SAMPLE_TAX_YEAR}
        scopeName="Member 1111A"
        expandedSaleKey="1-2"
        rowsFiltered={false}
        expandedSpecKey={null}
        setExpandedSpecKey={() => {}}
        costEntryKey={null}
        setCostEntryKey={() => {}}
        costEntryBusy={false}
        setCostEntryBusy={() => {}}
        onEditEvent={async () => {}}
        onOpenTaxClass={() => {}}
      />
    );
    const text = container.textContent ?? "";
    expect(text).toContain("loss of ₹•••• is ignored");
    expect(text).toContain("employer's value (₹•••• per share)");
    expect(text).not.toMatch(/10,000|1,293|7,327/);
  });
});

describe("TaxIncompleteSection privacy", () => {
  it("masks amounts in a left-out sale's note, both in the row and in its details", () => {
    const row = {
      sell_event_id: 9,
      lot_id: 4,
      instrument_name: "HDFC Bank Ltd",
      sell_date: "2026-08-01",
      account_label: "CDSL",
      units: "20",
      rule_ids: [],
      assumptions: [],
      quality: { state: "exact", label: "Exact", note: null, reasons: [] },
      quality_note: "You entered ₹5,000 for 100 units. Enter the cost of the other 70.",
    } as unknown as IncompleteRow;
    const { container } = render(
      <TaxIncompleteSection
        incompleteRows={[row]}
        privacy
        costEntryKey={null}
        setCostEntryKey={() => {}}
        costEntryBusy={false}
        setCostEntryBusy={() => {}}
        onEditEvent={async () => {}}
      />
    );
    const text = container.textContent ?? "";
    expect(text.match(/You entered ₹•••• for 100 units/g)).toHaveLength(2);
    expect(text).not.toContain("5,000");
  });
});
