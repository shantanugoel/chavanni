import { describe, expect, it } from "vitest";
import { accountNameWithOwner } from "./pan";

describe("accountNameWithOwner", () => {
  it("puts the masked owner PAN next to an account name", () => {
    expect(accountNameWithOwner("Manual · HOME-1", "ABCDE1234F")).toBe(
      "Manual · HOME-1 (••••••234F)"
    );
    expect(accountNameWithOwner("Manual · HOME-1", null)).toBe("Manual · HOME-1");
  });
});
