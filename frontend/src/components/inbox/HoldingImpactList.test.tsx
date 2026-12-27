import { render } from "@testing-library/react";
import type { ComponentProps } from "react";
import { describe, expect, it } from "vitest";
import type { components } from "../../api/schema";
import { BeforeAfter, HoldingImpactList, noneHeld } from "./HoldingImpactList";

type Impact = components["schemas"]["ReviewAccountImpactDto"];

/** What a person reads, with one space wherever the markup starts a new piece. */
function read(node: Element): string {
  const parts: string[] = [];
  const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) parts.push(walker.currentNode.textContent ?? "");
  return parts
    .join(" ")
    .replace(/\s+/g, " ")
    .replace(/([+−]) (?=[₹\d])/g, "$1")
    .trim();
}

const figure = (props: Partial<ComponentProps<typeof BeforeAfter>>) =>
  read(render(<BeforeAfter money before={null} after={null} privacy={false} {...props} />).container);

const impact = (changes: Partial<Impact>): Impact => ({
  account_id: 1,
  account_label: "Zerodha",
  owner_pan_masked: null,
  instrument_id: 10,
  instrument_name: "Sample Industries",
  isin: null,
  impact_kind: "units",
  before_units: "10",
  after_units: "20",
  delta_units: "10",
  before_cost: "500.00",
  after_cost: "500.00",
  before_value: null,
  after_value: null,
  delta_value: null,
  ...changes,
});

/** Each figure shown for one holding, by its label. */
function figures(changes: Partial<Impact>, currentOnly = false): Record<string, string> {
  const { container } = render(
    <HoldingImpactList impacts={[impact(changes)]} privacy={false} currentOnly={currentOnly} />
  );
  return Object.fromEntries(
    Array.from(container.querySelectorAll("dt")).map((dt) => [
      dt.textContent ?? "",
      read(dt.nextElementSibling as Element),
    ])
  );
}

describe("BeforeAfter", () => {
  it("shows both figures and the difference", () => {
    expect(figure({ before: "1000.00", after: "1500.00" })).toBe("₹1,000 → ₹1,500 +₹500");
    expect(figure({ before: "1500.00", after: "1000.00" })).toBe("₹1,500 → ₹1,000 −₹500");
  });

  it("prints a figure that stays the same once", () => {
    expect(figure({ before: "500.00", after: "500.00" })).toBe("₹500 No change");
  });

  it("shows paise when whole rupees would give the wrong difference", () => {
    expect(figure({ before: "1234.40", after: "1234.60" })).toBe("₹1,234.40 → ₹1,234.60 +₹0.20");
  });

  it("shows paise when two different amounts round to the same rupee", () => {
    expect(figure({ before: "1000.10", after: "1000.30" })).toBe("₹1,000.10 → ₹1,000.30 +₹0.20");
  });

  it("shows paise when the difference is under a rupee", () => {
    expect(figure({ before: "1000.00", after: "1000.50" })).toBe("₹1,000.00 → ₹1,000.50 +₹0.50");
  });

  it("ignores the API's difference when one of the figures is unknown", () => {
    expect(figure({ before: "500.00", after: null, delta: "0.00" })).toBe("₹500 → — No longer known");
  });

  it("goes by the API's difference when it sends one", () => {
    expect(figure({ before: "1000.00", after: "1000.50", delta: "0.49" })).toBe(
      "₹1,000.00 → ₹1,000.50 +₹0.49"
    );
  });

  it("says when a cost stops or starts being known for a holding that stays", () => {
    expect(figure({ before: "500.00", after: null })).toBe("₹500 → — No longer known");
    expect(figure({ before: null, after: "900.00" })).toBe("— → ₹900 Now known");
  });

  it("says an unknown cost is not known when nothing was held before, or nothing is left", () => {
    expect(figure({ before: "0.00", after: null, noneBefore: true })).toBe("— Not known");
    expect(figure({ before: null, after: "0.00", noneAfter: true })).toBe("— Not known");
  });

  it("shows only the current figure when nothing is being changed yet", () => {
    expect(figure({ before: "500.00", after: "900.00", currentOnly: true })).toBe("₹500");
  });
});

describe("HoldingImpactList", () => {
  it("leaves out a cost that stays the same when the units change", () => {
    expect(figures({})).toEqual({ Units: "10 → 20 +10" });
  });

  it("keeps an unknown cost on screen when the units change", () => {
    expect(figures({ before_cost: null, after_cost: null })).toEqual({
      Units: "10 → 20 +10",
      Cost: "— Not known",
    });
  });

  it("doesn't say 'No change' when only the known part of a cost changes", () => {
    expect(
      figures({ after_units: "10", delta_units: "0", before_cost: null, after_cost: null })
    ).toEqual({ Cost: "— Known part changes" });
  });

  it("says the cost is not known when a holding of unknown cost is added", () => {
    expect(
      figures({ before_units: "0", after_units: "10", before_cost: "0.00", after_cost: null })
    ).toEqual({ Units: "0 → 10 +10", Cost: "— Not known" });
  });

  it("says the cost is not known when all of a holding of unknown cost is sold", () => {
    expect(
      figures({
        before_units: "10",
        after_units: "0",
        delta_units: "-10",
        before_cost: null,
        after_cost: "0.00",
      })
    ).toEqual({ Units: "10 → 0 −10", Cost: "— Not known" });
  });

  it("still shows a known cost when a holding is added or all of it is sold", () => {
    expect(
      figures({ before_units: "0", after_units: "10", before_cost: "0.00", after_cost: "500.00" }).Cost
    ).toBe("₹0 → ₹500 +₹500");
    expect(
      figures({
        before_units: "10",
        after_units: "0",
        delta_units: "-10",
        before_cost: "500.00",
        after_cost: "0.00",
      }).Cost
    ).toBe("₹500 → ₹0 −₹500");
  });

  it("uses the API's difference for a stated value", () => {
    expect(
      figures({
        impact_kind: "custom",
        before_units: "1",
        after_units: "1",
        delta_units: "0",
        before_value: "1000.00",
        after_value: "1000.50",
        delta_value: "0.49",
      })
    ).toEqual({ "Stated value": "₹1,000.00 → ₹1,000.50 +₹0.49" });
  });

  // A custom asset that stays held as one unit, whose cost isn't known.
  const flat: Partial<Impact> = {
    impact_kind: "custom",
    before_units: "1",
    after_units: "1",
    delta_units: "0",
    before_cost: null,
    after_cost: null,
  };

  it("says a stated value is no longer known when its only valuation is deleted", () => {
    expect(
      figures({ ...flat, before_value: "600000.00", after_value: null, delta_value: "-600000.00" })
    ).toEqual({ "Stated value": "₹6,00,000 → — No longer known", Cost: "— Not known" });
  });

  it("says a stated value is now known when a held asset gets its first valuation", () => {
    expect(
      figures({ ...flat, before_value: null, after_value: "600000.00", delta_value: "600000.00" })
    ).toEqual({ "Stated value": "— → ₹6,00,000 Now known", Cost: "— Not known" });
  });

  it("still counts a stated value from ₹0 when the asset is added, and to ₹0 when it is removed", () => {
    expect(
      figures({
        ...flat,
        before_units: "0",
        delta_units: "1",
        before_value: null,
        after_value: "600000.00",
        delta_value: "600000.00",
      })["Stated value"]
    ).toBe("₹0 → ₹6,00,000 +₹6,00,000");
    expect(
      figures({
        ...flat,
        after_units: "0",
        delta_units: "-1",
        before_value: "600000.00",
        after_value: null,
        delta_value: "-600000.00",
      })["Stated value"]
    ).toBe("₹6,00,000 → ₹0 −₹6,00,000");
  });

  it("shows what is held now while the change still needs details", () => {
    expect(figures({ after_units: "10", delta_units: "0" }, true)).toEqual({
      Units: "10",
      Cost: "₹500",
    });
  });
});

describe("noneHeld", () => {
  it("is true only when every listed holding has no units on that side", () => {
    const added = impact({ before_units: "0", after_units: "10" });
    expect(noneHeld([added], "before_units")).toBe(true);
    expect(noneHeld([added], "after_units")).toBe(false);
    expect(noneHeld([added, impact({})], "before_units")).toBe(false);
  });

  it("is false when no holding is listed", () => {
    expect(noneHeld([], "before_units")).toBe(false);
    expect(noneHeld(undefined, "after_units")).toBe(false);
  });
});

describe("a tiny change in units", () => {
  it.each([
    ["10", "10.00001", "0.00001", "10 → 10.00001 +0.00001"],
    [
      "1000000000",
      "1000000000.00000001",
      "0.00000001",
      "1,00,00,00,000 → 1,00,00,00,000.00000001 +0.00000001",
    ],
  ])("shows %s becoming %s as a change", (before_units, after_units, delta_units, shown) => {
    expect(figures({ before_units, after_units, delta_units }).Units).toBe(shown);
  });
});
