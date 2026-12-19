import { afterEach, describe, expect, it, vi } from "vitest";
import { apiJson } from "./api";

afterEach(() => vi.unstubAllGlobals());

describe("apiJson network errors", () => {
  it("says Chavanni can't be reached for reads", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    await expect(apiJson("/api/overview")).rejects.toThrow("Chavanni can't be reached.");
  });

  it("says a failed save may already be saved and retrying is safe", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    await expect(
      apiJson("/api/manual-events", { method: "POST", body: "{}" })
    ).rejects.toThrow(/may already be saved.*Save again is safe/);
  });
});
