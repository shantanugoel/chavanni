import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ReconcilePage } from "./ReconcilePage";

describe("ReconcilePage empty state", () => {
  it("says nothing has been checked yet and never looks green", () => {
    const { container } = render(
      <ReconcilePage rows={[]} privacy={false} onFixOpeningLot={() => {}} />
    );
    expect(screen.getAllByText("Nothing checked yet").length).toBeGreaterThan(0);
    expect(screen.queryByText("All statements match")).toBeNull();
    expect(container.innerHTML).not.toContain("text-[var(--cv-gain)]");
    expect(screen.getByText(/Statement closing balances will be compared here/)).toBeTruthy();
  });
});
