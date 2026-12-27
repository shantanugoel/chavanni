import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { components } from "../api/schema";
import { OverlapRiskPage } from "./OverlapRiskPage";

vi.mock("../charts/LedgerChart", () => ({ LedgerChart: () => null }));

type LookThroughResponse = components["schemas"]["LookThroughResponse"];
type PlanAuditRowDto = components["schemas"]["PlanAuditRowDto"];

const fund = (instrument_id: number, plan_type: string, market_value: string | null): PlanAuditRowDto => ({
  instrument_id,
  scheme_name: `Sample Fund ${instrument_id}`,
  isin: null,
  plan_type,
  market_value,
  ter: null,
  estimated_annual_drag: null,
});

function lookThrough(plan: Partial<LookThroughResponse>): LookThroughResponse {
  return {
    base_description: "",
    coverage_description: "",
    stock_pct_base: "",
    total_value: "1000.00",
    covered_value: "0.00",
    uncovered_value: "1000.00",
    coverage_pct: "0.0",
    not_in_shares_value: "0.00",
    coverage_quality: { state: "exact", label: "Exact", note: null, link_path: null, reasons: [] },
    effective_stocks: null,
    top_10_concentration_pct: null,
    underlying_stocks: [],
    funds: [],
    uncovered_holdings: [],
    overlap_matrix: [],
    asset_allocation: [],
    sector_allocation: [],
    market_cap_allocation: [],
    plan_audit: [],
    regular_plan_value: "0.00",
    estimated_annual_commission_drag: null,
    all_direct: false,
    plan_audit_notes: [],
    ...plan,
  };
}

const page = (plan: Partial<LookThroughResponse>) =>
  render(<OverlapRiskPage data={lookThrough(plan)} privacy={false} themeKey="light" />);

describe("OverlapRiskPage plan audit", () => {
  it("shows no yearly cost, what is unknown and which funds have no price", () => {
    page({
      plan_audit: [fund(1, "regular", null), fund(2, "unknown", "1000.00")],
      regular_plan_value: null,
      plan_audit_notes: ["Expense ratios are missing.", "1 fund has no price."],
    });

    expect(screen.queryByText(/All Direct|Switching|10-yr/)).toBeNull();
    expect(screen.getAllByText("Expense ratios are missing.")).toHaveLength(2);
    expect(screen.getByText("1 fund has no price.")).toBeTruthy();
    const unpriced = screen.getByRole("row", { name: /Sample Fund 1/ });
    expect(unpriced.textContent).toContain("Regular");
    expect(unpriced.textContent).not.toContain("₹");
    expect(screen.getByRole("row", { name: /Sample Fund 2/ }).textContent).toContain("Unknown");
  });

  it("says All Direct only when the figures say every fund is Direct", () => {
    page({
      plan_audit: [fund(1, "direct", "1000.00")],
      all_direct: true,
      estimated_annual_commission_drag: "0.00",
    });

    expect(screen.getByText(/All Direct/)).toBeTruthy();
  });

  it("has no plan table or All Direct claim without mutual funds", () => {
    page({});

    expect(screen.getByText("No mutual funds")).toBeTruthy();
    expect(screen.queryByText(/All Direct/)).toBeNull();
    expect(screen.queryByText("Direct vs Regular Plan Audit")).toBeNull();
  });
});
