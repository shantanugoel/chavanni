import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import { QualityBadge, QualityUiContext } from "./QualityBadge";

type QualityDto = components["schemas"]["QualityDto"];

const incompleteQuality = {
  state: "incomplete",
  label: "Incomplete",
  note: "Incomplete — leaves something out. Cost unknown: 1 item, affected value ₹391,600.00.",
  link_path: "/holdings?instrument=7",
  link_label: "Enter cost & date",
  reasons: [
    {
      code: "cost_unknown",
      label: "Cost unknown",
      note:
        "The statement lists the units but not what was paid. 1 item affected; affected value ₹391,600.00. The total is ₹1,483,600.00.",
      count: 1,
      value: "391600.00",
      value_unknown: false,
      link_path: "/holdings?instrument=7",
      link_label: "Enter cost & date",
    },
  ],
} as QualityDto;

const unknownQuality = {
  state: "unknown",
  label: "Unknown",
  note: "The value is not known.",
  link_path: null,
  link_label: null,
  reasons: [
    {
      code: "price_missing",
      label: "Price missing",
      note: "No price is stored for 1 item; the amount is not known.",
      count: 1,
      value: null,
      value_unknown: true,
      link_path: null,
      link_label: null,
    },
  ],
} as QualityDto;

describe("QualityBadge", () => {
  it("shows no badge for an exact figure", () => {
    render(
      <QualityBadge
        quality={{ ...incompleteQuality, state: "exact", label: "Exact" }}
        subject="Net worth"
      />
    );
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("names its figure and explains the quality note with the fix link", async () => {
    const user = userEvent.setup();
    const navigate = vi.fn();
    render(
      <QualityUiContext.Provider value={{ privacy: false, navigate }}>
        <QualityBadge quality={incompleteQuality} subject="Net worth" />
      </QualityUiContext.Provider>
    );

    const badge = screen.getByRole("button", { name: "Explain Net worth: Incomplete" });
    expect(screen.getByText("Incomplete")).toBeTruthy();
    await user.click(badge);
    const tip = screen.getByRole("tooltip");
    expect(tip.textContent).toContain("Cost unknown: The statement lists the units but not what was paid.");
    expect(tip.textContent).toContain("1 item affected; affected value ₹391,600.00.");
    expect(tip.textContent).toContain("The total is ₹1,483,600.00.");

    await user.click(screen.getByRole("link", { name: /Enter cost & date/ }));
    expect(navigate).toHaveBeenCalledWith("/holdings?instrument=7");
  });

  it("hides every rupee amount in privacy mode, including from the explanation", async () => {
    const user = userEvent.setup();
    render(
      <QualityUiContext.Provider value={{ privacy: true, navigate: () => {} }}>
        <QualityBadge quality={incompleteQuality} subject="Holdings invested" />
      </QualityUiContext.Provider>
    );
    await user.click(screen.getByRole("button", { name: "Explain Holdings invested: Incomplete" }));
    const tip = screen.getByRole("tooltip");
    expect(tip.textContent).toContain("affected value ₹••••");
    expect(tip.textContent).toContain("The total is ₹••••.");
    expect(tip.textContent).not.toContain("391,600");
    expect(tip.textContent).not.toContain("1,483,600");
  });

  it("explains an unknown amount without inventing zero and hides the link when the panel handles it", async () => {
    const user = userEvent.setup();
    const navigate = vi.fn();
    const fix = vi.fn(() => true);
    render(
      <QualityUiContext.Provider
        value={{
          privacy: false,
          navigate,
          fix,
          hideLink: (q) => !q.reasons?.some((r) => r.code === "cost_unknown"),
        }}
      >
        <QualityBadge quality={unknownQuality} subject="Day change" compact />
      </QualityUiContext.Provider>
    );
    await user.click(screen.getByRole("button", { name: "Explain Day change: Unknown" }));
    const tip = screen.getByRole("tooltip");
    expect(tip.textContent).toContain("No price is stored for 1 item; the amount is not known.");
    expect(tip.textContent).not.toContain("₹0");
    expect(screen.queryByRole("link")).toBeNull();
    expect(navigate).not.toHaveBeenCalled();
    expect(fix).not.toHaveBeenCalled();
  });
});
