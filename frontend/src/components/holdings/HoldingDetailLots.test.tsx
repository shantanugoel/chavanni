import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import { QualityUiContext } from "../common/QualityBadge";
import { HoldingDetailLots } from "./HoldingDetailLots";

type Detail = components["schemas"]["HoldingDetailResponse"];

const RATE_PATH = "/settings?tab=system&fx_date=2019-03-01";

const reasons: Record<string, Record<string, unknown>> = {
  fx_rate_missing: { link_path: RATE_PATH, link_label: "Enter exchange rate" },
  cost_unknown: {},
  purchase_date_unknown: {},
};

function renderLot(codes: string[]) {
  const navigate = vi.fn();
  const onEnterCost = vi.fn();
  const detail = {
    events: [],
    lots: [
      {
        lot_id: 1,
        event_id: 7,
        account_id: 1,
        account_label: "Test Broker",
        owner_pan: null,
        acq_date: "2019-03-01",
        remaining_units: "10",
        cost_with_fees: null,
        cost_known: false,
        instrument_name: "Sample Share",
        quality: {
          state: "unknown",
          label: "Unknown",
          reasons: codes.map((code) => ({ code, count: 1, ...reasons[code] })),
        },
      },
    ],
  } as unknown as Detail;
  render(
    <QualityUiContext.Provider value={{ navigate }}>
      <HoldingDetailLots detail={detail} privacy={false} onEnterCost={onEnterCost} />
    </QualityUiContext.Provider>
  );
  return { navigate, onEnterCost };
}

describe("HoldingDetailLots missing figures", () => {
  it("asks only for the rate when the cost waits on nothing else", () => {
    const { navigate } = renderLot(["fx_rate_missing"]);
    expect(screen.queryByRole("button", { name: /Enter cost/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Enter exchange rate" }));
    expect(navigate).toHaveBeenCalledWith(RATE_PATH);
  });

  it.each(["cost_unknown", "purchase_date_unknown"])(
    "offers the cost form for %s, beside the rate when that is missing too",
    (code) => {
      const { onEnterCost } = renderLot([code, "fx_rate_missing"]);
      expect(screen.getByRole("button", { name: "Enter exchange rate" })).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: /Enter cost/ }));
      expect(onEnterCost).toHaveBeenCalledWith(7);
    }
  );
});
