import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { components } from "../../api/schema";
import { TaxRealizedTab, realizedEmptyMessage } from "./TaxRealizedTab";

type GainsResponse = components["schemas"]["GainsResponse"];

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
