import { describe, expect, it } from "vitest";
import { chosenAccountId, manualAccountChoices } from "./manualAccounts";

const A = "ABCDE1234F";
const B = "QQQQQ1111Q";
const account = (id: number, kind: string, owner_pan: string | null) => ({
  id,
  kind,
  institution: "Broker",
  external_id: `ACC-${id}`,
  owner_pan,
  status: "active",
});
const accounts = [
  account(1, "demat", A),
  account(2, "demat", B),
  account(3, "fixed_income", A),
  account(4, "mf_folio", A),
  account(5, "nps", A),
  account(6, "demat", null),
];
const ids = (pan: string, kind: string) =>
  manualAccountChoices(accounts, pan, kind).map((a) => a.id);

describe("accounts offered in the manual entry form (issue #153)", () => {
  it("lists only this person's accounts that can hold the asset", () => {
    expect(ids(A, "equity")).toEqual([1]);
    expect(ids(A, "mutual_fund")).toEqual([1, 4]);
    expect(ids(A, "epf")).toEqual([3]);
    expect(ids(A, "nps")).toEqual([]);
    expect(ids(B, "equity")).toEqual([2]);
  });

  it("drops the picked account when the person or the asset changes", () => {
    expect(chosenAccountId(accounts, { pan: A, kind: "equity", account_id: "1" })).toBe("1");
    expect(chosenAccountId(accounts, { pan: B, kind: "equity", account_id: "1" })).toBe("");
    expect(chosenAccountId(accounts, { pan: A, kind: "ppf", account_id: "1" })).toBe("");
  });
});
