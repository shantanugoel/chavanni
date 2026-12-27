import { render } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import { OverviewMovers } from "./OverviewMovers";

type OverviewResponse = components["schemas"]["OverviewResponse"];

describe("OverviewMovers with nothing below cost", () => {
  it.each([
    [2, 0, "unknown cost or no price"],
    [2, 2, "unknown cost or no exchange rate"],
    [3, 1, "unknown cost, no price or no exchange rate"],
  ])("names why %i holdings are left out when %i lack a rate", (unpriced, rateMissing, why) => {
    const { container } = render(
      <OverviewMovers
        data={
          {
            scope_label: "Family",
            top_gainers: [
              { instrument_id: 1, name: "Sample Share", kind: "equity", unrealized_gain: "10" },
            ],
            top_losers: [],
            cost_unknown_count: 0,
            unpriced_count: unpriced,
            rate_missing_count: rateMissing,
          } as unknown as OverviewResponse
        }
        privacy={false}
        onNavigate={vi.fn()}
      />
    );
    expect(container.textContent).toContain(`Holdings with ${why} are not included.`);
  });
});
