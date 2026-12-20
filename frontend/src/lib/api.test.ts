import { afterEach, describe, expect, it, vi } from "vitest";
import { apiJson } from "./api";

afterEach(() => vi.unstubAllGlobals());

describe("apiJson network errors", () => {
  it("says Chavanni can't be reached for reads", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    await expect(apiJson("/api/overview")).rejects.toThrow("Chavanni can't be reached.");
  });

  it("says a failed save with a save key may already be saved and retrying is safe", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    await expect(
      apiJson("/api/manual-events", {
        method: "POST",
        body: JSON.stringify({ save_key: "k-1", amount: "100" }),
      })
    ).rejects.toThrow(/may already be saved.*Save again in this form is safe/);
  });

  it("passes a cancelled request's AbortError through unchanged", async () => {
    const abort = new DOMException("The operation was aborted.", "AbortError");
    vi.stubGlobal("fetch", vi.fn(async () => { throw abort; }));
    await expect(apiJson("/api/overview")).rejects.toBe(abort);
  });

  it("does not say a save may be safe for writes without a save key", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    await expect(
      apiJson("/api/settings/mcp-tokens", { method: "POST", body: JSON.stringify({ label: "x" }) })
    ).rejects.toThrow(/^Chavanni can't be reached\.$/);
  });
});
