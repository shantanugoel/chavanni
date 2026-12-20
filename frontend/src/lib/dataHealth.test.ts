import { describe, expect, it } from "vitest";
import { groupHealthItems } from "./dataHealth";

describe("groupHealthItems", () => {
  it("keeps each item's own explanation even for the same code", () => {
    const items = [
      {
        key: "blocked",
        code: "folio_link_unverified",
        label: "Fund folio choice not used",
        explanation: "The chosen link is blocked by demat data.",
      },
      {
        key: "question",
        code: "folio_link_unverified",
        label: "Choose a fund folio",
        explanation: "Nothing is linked until you choose one of these folios.",
      },
    ];
    const groups = groupHealthItems(items);
    expect(groups).toHaveLength(2);
    expect(groups[0].explanation).toBe(items[0].explanation);
    expect(groups[1].explanation).toBe(items[1].explanation);
    expect(groups[0].key).not.toBe(groups[1].key);
  });

  it("still groups items with the same code and explanation", () => {
    const items = [
      { key: "a", code: "units_mismatch", label: "Units mismatch", explanation: "Same text" },
      { key: "b", code: "units_mismatch", label: "Units mismatch", explanation: "Same text" },
    ];
    expect(groupHealthItems(items)).toHaveLength(1);
  });
});
