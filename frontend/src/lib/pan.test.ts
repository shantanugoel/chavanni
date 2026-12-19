import { describe, expect, it } from "vitest";
import { accountNameWithOwner, maskPanText, setKnownPans } from "./pan";

describe("accountNameWithOwner", () => {
  it("puts the masked owner PAN next to an account name", () => {
    expect(accountNameWithOwner("Manual · HOME-1", "ABCDE1234F")).toBe(
      "Manual · HOME-1 (••••••234F)"
    );
    expect(accountNameWithOwner("Manual · HOME-1", null)).toBe("Manual · HOME-1");
  });
});

describe("maskPanText", () => {
  it("masks a PAN even when it is glued inside a longer file name", () => {
    setKnownPans([]);
    expect(maskPanText("idAAAPZ5454Q01011990.csv")).toBe("id••••••454Q01011990.csv");
    expect(maskPanText("report-ZZZZZ9999Z-2026.csv")).toBe("report-••••••999Z-2026.csv");
  });

  it("masks the family's own PAN in any spelling", () => {
    setKnownPans(["ABCDE1234F"]);
    expect(maskPanText("ABCDE 1234 F statement.csv")).toBe("••••••234F statement.csv");
    expect(maskPanText("abcde-1234-f.csv")).toBe("••••••234F.csv");
    setKnownPans([]);
  });
});
