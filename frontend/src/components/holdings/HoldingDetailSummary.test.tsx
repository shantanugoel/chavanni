// @vitest-environment jsdom
import { render, screen } from "@testing-library/react";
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
  });
});
