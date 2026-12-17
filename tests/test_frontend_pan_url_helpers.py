"""Frontend URL/PAN helpers stay safe without a browser (issues #85 review findings).

Node 24 strips TypeScript types, so the pure helpers in frontend/src/lib can be exercised directly.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r"""
import assert from "node:assert/strict";
import { splitPanFromSearch, splitPanFromHash } from "./frontend/src/lib/pan.ts";
import { buildSameOriginUrl, normalizeSpaPathname } from "./frontend/src/lib/url.ts";

const PAN = "ABCDE1234F";
const PAN2 = "FGHIJ5678K";

// splitPanFromSearch: case- and encoding-insensitive keys, all occurrences removed.
for (const q of ["?PAN=" + PAN, "?Pan=" + PAN, "?%50%41%4e=" + PAN, "?p%61n=" + PAN]) {
  const r = splitPanFromSearch(q);
  assert.equal(r.panRef, null, q);
  assert.equal(r.search, "", q);
}
assert.deepEqual(splitPanFromSearch("?Pan=" + PAN + "&foo=1"), {
  panRef: null,
  search: "?foo=1",
});
assert.deepEqual(splitPanFromSearch("?pan=" + PAN + "&PAN=" + PAN2), {
  panRef: null,
  search: "",
});
assert.deepEqual(splitPanFromSearch("?pan_id=p123456789012&PAN=" + PAN + "&Foo=Bar"), {
  panRef: "p123456789012",
  search: "?Foo=Bar",
});
assert.deepEqual(splitPanFromSearch("?PAN_ID=p123456789012"), {
  panRef: "p123456789012",
  search: "",
});
assert.deepEqual(splitPanFromSearch("?foo=1&bar=2"), { panRef: null, search: "?foo=1&bar=2" });

assert.deepEqual(splitPanFromSearch("?foo=safe&foo=" + PAN + "&bar=1"), {
  panRef: null,
  search: "?foo=safe&bar=1",
});
assert.deepEqual(splitPanFromSearch("?pan_id=" + PAN + "&pan_id=p123456789012"), {
  panRef: "p123456789012",
  search: "",
});
assert.deepEqual(splitPanFromSearch("?%2550%2541%254e=secret&foo=%2541BCDE1234F"), {
  panRef: null,
  search: "",
});

// splitPanFromHash: key case, encoding, and PAN-shaped values in hash queries.
assert.deepEqual(splitPanFromHash("#tax?PAN=" + PAN), { panRef: null, hash: "#tax" });
assert.deepEqual(splitPanFromHash("#tax?Pan=" + PAN + "&instrument=1"), {
  panRef: null,
  hash: "#tax?instrument=1",
});
assert.deepEqual(splitPanFromHash("#tax?%50%41%4e=" + PAN + "&instrument=1"), {
  panRef: null,
  hash: "#tax?instrument=1",
});
assert.deepEqual(splitPanFromHash("#tax?pan=" + PAN + "&PAN=" + PAN2), {
  panRef: null,
  hash: "#tax",
});
assert.deepEqual(splitPanFromHash("#tax?foo=" + PAN + "&bar=1"), {
  panRef: null,
  hash: "#tax?bar=1",
});
assert.deepEqual(splitPanFromHash("#tax?foo=" + PAN.toLowerCase() + "&bar=1"), {
  panRef: null,
  hash: "#tax?bar=1",
});
assert.deepEqual(splitPanFromHash("#tax?foo=safe&foo=" + PAN), {
  panRef: null,
  hash: "#tax?foo=safe",
});
assert.deepEqual(splitPanFromHash("#tax?foo=" + PAN + "&foo=safe"), {
  panRef: null,
  hash: "#tax?foo=safe",
});
assert.deepEqual(splitPanFromHash("#tax?foo=safe&foo=" + PAN + "&bar=1"), {
  panRef: null,
  hash: "#tax?foo=safe&bar=1",
});

assert.deepEqual(splitPanFromHash("#tax?pan_id=p123456789012&pan=" + PAN), {
  panRef: "p123456789012",
  hash: "#tax",
});
assert.deepEqual(splitPanFromHash("#" + PAN), { panRef: null, hash: "" });

// buildSameOriginUrl / normalizeSpaPathname: always same-origin path-only, never throws.
const origin = "https://app.example";
assert.equal(normalizeSpaPathname("//tax"), "/tax");
assert.equal(normalizeSpaPathname("///evil.com"), "/evil.com");
assert.equal(normalizeSpaPathname("/\\evil.com"), "/evil.com");
assert.equal(normalizeSpaPathname("/%2Fevil.com"), "/%2Fevil.com");
assert.equal(normalizeSpaPathname(""), "/");
for (const pathname of [
  "//tax",
  "///tax",
  "//evil.com",
  "/\\evil.com",
  "/%2Fevil.com",
  "/\t//evil.com",
  "http://evil.com/x",
]) {
  const out = buildSameOriginUrl(pathname, "?foo=1", "#tax", origin);
  assert.ok(out.startsWith("/"), [pathname, out]);
  assert.ok(!out.startsWith("//"), [pathname, out]);
  assert.ok(!out.startsWith("/\\"), [pathname, out]);
  assert.ok(!out.includes("\\"), [pathname, out]);
  const u = new URL(out, origin);
  assert.equal(u.origin, origin, [pathname, out]);
  assert.equal(u.search, "?foo=1", [pathname, out]);
  assert.equal(u.hash, "#tax", [pathname, out]);
}
assert.equal(buildSameOriginUrl("//tax", "", "#overview", origin), "/tax#overview");
assert.equal(buildSameOriginUrl("/%2Fevil.com", "", "", origin), "/%2Fevil.com");
// Dot-segment paths whose resolved pathname can start with `//` stay same-origin.
for (const pathname of [
  "/.//evil.com",
  "/..//evil.com",
  "/a/..//evil.com",
  "/%2e//evil.com",
  "/%2e%2e//evil.com",
]) {
  const out = buildSameOriginUrl(pathname, "?foo=1", "#tax", origin);
  assert.ok(out.startsWith("/"), [pathname, out]);
  assert.ok(!out.startsWith("//"), [pathname, out]);
  assert.ok(!out.startsWith("/\\"), [pathname, out]);
  assert.ok(!out.includes("//"), [pathname, out]);
  const u = new URL(out, origin);
  assert.equal(u.origin, origin, [pathname, out]);
  assert.equal(u.search, "?foo=1", [pathname, out]);
  assert.equal(u.hash, "#tax", [pathname, out]);
}
// A full URL supplied as a pathname is still a same-origin path.
assert.equal(buildSameOriginUrl("http://evil.com/x", "", "", origin), "/http:/evil.com/x");

// Fuzz a few thousand generated pathnames: output must always resolve to the same origin.
let seed = 0x5eed1234;
const next = () => {
  seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
  return seed;
};
const parts = [
  "",
  ".",
  "..",
  "%2e",
  "%2e%2e",
  "evil.com",
  "tax",
  "a",
  "http:",
  "@evil.com",
  "127.0.0.1:9999",
  "..%2f",
];
const seps = ["/", "//", "///", "\\", "/./", "/../", "%2f", "%5c", "/%2e/"];
const prefixes = ["/", "//", "///", "/\\", ""];
for (let i = 0; i < 4000; i++) {
  const count = 1 + (next() % 4);
  let pathname = prefixes[next() % prefixes.length];
  for (let j = 0; j < count; j++) {
    if (j > 0) pathname += seps[next() % seps.length];
    pathname += parts[next() % parts.length];
  }
  const out = buildSameOriginUrl(pathname, "?foo=1", "#tax", origin);
  assert.ok(out.startsWith("/"), [pathname, out]);
  assert.ok(!out.startsWith("//"), [pathname, out]);
  assert.ok(!out.startsWith("/\\"), [pathname, out]);
  assert.ok(!out.includes("\\"), [pathname, out]);
  assert.ok(!out.includes("//"), [pathname, out]);
  const u = new URL(out, origin);
  assert.equal(u.origin, origin, [pathname, out]);
  assert.equal(u.search, "?foo=1", [pathname, out]);
  assert.equal(u.hash, "#tax", [pathname, out]);
}
"""


def test_frontend_pan_and_url_helpers() -> None:
    node = shutil.which("node")
    assert node is not None, "node is required to test the frontend helpers"
    version = subprocess.run(
        [node, "--version"], cwd=ROOT, capture_output=True, text=True, check=False
    ).stdout.strip()
    match = re.match(r"v?(\d+)\.(\d+)", version)
    assert match is not None, f"could not parse node version from {version!r}"
    major, minor = int(match.group(1)), int(match.group(2))
    assert (major, minor) >= (22, 6), (
        f"Node 22.6 or newer is required to strip TypeScript types from the frontend helpers; "
        f"found {version}"
    )
    result = subprocess.run(
        [node, "--input-type=module", "-e", SCRIPT],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
