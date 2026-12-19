import { describe, expect, it } from "vitest";
import { emptyCorporateActionForm, readyForPreview } from "./corporateAction";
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
