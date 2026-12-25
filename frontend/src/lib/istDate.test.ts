import { describe, expect, it } from "vitest";
import { currentFyIst } from "./istDate";

describe("currentFyIst", () => {
  it("rolls over at midnight IST on 1 April", () => {
    expect(currentFyIst(new Date("2026-03-31T17:00:00Z"))).toBe("2025-26"); // 22:30 IST, 31 Mar
    expect(currentFyIst(new Date("2026-03-31T20:00:00Z"))).toBe("2026-27"); // 01:30 IST, 1 Apr
    expect(currentFyIst(new Date("2026-12-01T06:00:00Z"))).toBe("2026-27");
    expect(currentFyIst(new Date("2027-03-31T20:00:00Z"))).toBe("2027-28");
  });
});
