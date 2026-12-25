import { describe, expect, it } from "vitest";
import { buildSameOriginUrl, normalizeSpaPathname } from "./url";

const ORIGIN = "https://app.example";

describe("normalizeSpaPathname and buildSameOriginUrl", () => {
  it("keeps malformed, protocol-relative, backslash, and dot-segment paths same-origin", () => {
    expect(normalizeSpaPathname("//tax")).toBe("/tax");
    expect(normalizeSpaPathname("///evil.com")).toBe("/evil.com");
    expect(normalizeSpaPathname("/\\evil.com")).toBe("/evil.com");
    expect(normalizeSpaPathname("/%2Fevil.com")).toBe("/%2Fevil.com");
    expect(normalizeSpaPathname("")).toBe("/");
    expect(buildSameOriginUrl("//tax", "", "#overview", ORIGIN)).toBe("/tax#overview");
    expect(buildSameOriginUrl("/%2Fevil.com", "", "", ORIGIN)).toBe("/%2Fevil.com");
    expect(buildSameOriginUrl("http://evil.com/x", "", "", ORIGIN)).toBe("/http:/evil.com/x");

    for (const pathname of [
      "//tax",
      "///tax",
      "//evil.com",
      "/\\evil.com",
      "/%2Fevil.com",
      "/\t//evil.com",
      "http://evil.com/x",
      "/.//evil.com",
      "/..//evil.com",
      "/a/..//evil.com",
      "/%2e//evil.com",
      "/%2e%2e//evil.com",
    ]) {
      const out = buildSameOriginUrl(pathname, "?foo=1", "#tax", ORIGIN);
      expect(out.startsWith("/")).toBe(true);
      expect(out.startsWith("//")).toBe(false);
      expect(out.startsWith("/\\")).toBe(false);
      expect(out).not.toContain("\\");
      expect(out).not.toContain("//");
      const u = new URL(out, ORIGIN);
      expect(u.origin).toBe(ORIGIN);
      expect(u.search).toBe("?foo=1");
      expect(u.hash).toBe("#tax");
    }
  });

  it("never produces a cross-origin URL over generated pathnames", () => {
    let seed = 0x5eed1234;
    const next = () => {
      seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
      return seed;
    };
    const parts = [
      "", ".", "..", "%2e", "%2e%2e", "evil.com", "tax", "a",
      "http:", "@evil.com", "127.0.0.1:9999", "..%2f",
    ];
    const seps = ["/", "//", "///", "\\", "/./", "/../", "%2f", "%5c", "/%2e/"];
    const prefixes = ["/", "//", "///", "/\\", ""];

    for (let i = 0; i < 600; i++) {
      const count = 1 + (next() % 4);
      let pathname = prefixes[next() % prefixes.length];
      for (let j = 0; j < count; j++) {
        if (j > 0) pathname += seps[next() % seps.length];
        pathname += parts[next() % parts.length];
      }
      const out = buildSameOriginUrl(pathname, "?foo=1", "#tax", ORIGIN);
      expect(out.startsWith("/")).toBe(true);
      expect(out.startsWith("//")).toBe(false);
      expect(out).not.toContain("\\");
      expect(out).not.toContain("//");
      const u = new URL(out, ORIGIN);
      expect(u.origin).toBe(ORIGIN);
      expect(u.search).toBe("?foo=1");
      expect(u.hash).toBe("#tax");
    }
  });
});
