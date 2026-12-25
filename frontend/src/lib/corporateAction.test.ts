import { describe, expect, it } from "vitest";
import {
  actionKindWord,
  corporateActionBody,
  emptyCorporateActionForm,
  formFromSaved,
  isEditableActionKind,
  maxAllotmentDate,
  readyForPreview,
  unitWord,
} from "./corporateAction";
import { todayIst } from "./istDate";

describe("readyForPreview", () => {
  it("does not send an empty demerger that would change nothing", () => {
    const form = { ...emptyCorporateActionForm(todayIst()), kind: "DEMERGER" as const };
    expect(readyForPreview(form)).toBe(false);
  });

  it("lets a company name without an ISIN reach the preview so the server says the ISIN is needed", () => {
    const merger = {
      ...emptyCorporateActionForm(todayIst()),
      kind: "MERGER" as const,
      newName: "New Ltd",
    };
    expect(readyForPreview(merger)).toBe(true);
    const demerger = { ...merger, kind: "DEMERGER" as const };
    expect(readyForPreview(demerger)).toBe(true);
  });

  it("still allows a parent-only demerger with a cost share", () => {
    const demerger = {
      ...emptyCorporateActionForm(todayIst()),
      kind: "DEMERGER" as const,
      costPct: "25",
    };
    expect(readyForPreview(demerger)).toBe(true);
  });
});

describe("corporateAction form payload and helpers", () => {
  it("maps bonus and split form inputs to API ratios and round-trips saved records", () => {
    const defaults = emptyCorporateActionForm("2021-03-01");
    const bonus = { ...defaults, held: "2", received: "1", allotmentDate: "2021-03-05" };
    const split = { ...defaults, kind: "SPLIT" as const, held: "1", received: "5", allotmentDate: "2021-03-05" };

    expect(corporateActionBody(defaults, 7)).toMatchObject({ ratio_num: "1", ratio_den: "1" });
    expect(corporateActionBody(bonus, 7)).toMatchObject({
      ratio_num: "1",
      ratio_den: "2",
      allotment_date: "2021-03-05",
    });
    expect(corporateActionBody(split, 7)).toMatchObject({
      ratio_num: "5",
      ratio_den: "1",
      allotment_date: null,
    });
    expect(
      formFromSaved({
        action_kind: "BONUS",
        ex_date: "2021-03-01",
        allotment_date: null,
        ratio_num: "1",
        ratio_den: "2",
      })
    ).toEqual({
      kind: "BONUS",
      exDate: "2021-03-01",
      allotmentDate: "",
      held: "2",
      received: "1",
    });
  });

  it("formats kind words, editability, allotment lead date, and singular/plural units", () => {
    expect(actionKindWord("DEMERGER")).toBe("demerger");
    expect(isEditableActionKind("DEMERGER")).toBe(true);
    expect(isEditableActionKind("BONUS")).toBe(true);
    expect(maxAllotmentDate("2026-12-18", 30)).toBe("2027-01-17");
    expect(unitWord("1", true)).toBe("share");
    expect(unitWord("2", true)).toBe("shares");
    expect(unitWord("1", false)).toBe("unit");
    expect(unitWord("2", false)).toBe("units");
    expect(
      formFromSaved({
        action_kind: "DEMERGER",
        ex_date: "2021-03-01",
        allotment_date: null,
        ratio_num: "1",
        ratio_den: "1",
      }).kind
    ).toBe("DEMERGER");
  });
});
