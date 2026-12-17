"""Frontend URL/PAN helpers stay safe without a browser (issues #85 review findings).

Node 24 strips TypeScript types, so the pure helpers in frontend/src/lib can be exercised directly.
"""

from __future__ import annotations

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
  assert.equal(r.panRef, PAN, q);
  assert.equal(r.search, "", q);
}
assert.deepEqual(splitPanFromSearch("?Pan=" + PAN + "&foo=1"), {
  panRef: PAN,
  search: "?foo=1",
});
assert.deepEqual(splitPanFromSearch("?pan=" + PAN + "&PAN=" + PAN2), {
  panRef: PAN,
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

// splitPanFromHash: key case, encoding, and PAN-shaped values in hash queries.
assert.deepEqual(splitPanFromHash("#tax?PAN=" + PAN), { panRef: PAN, hash: "#tax" });
assert.deepEqual(splitPanFromHash("#tax?Pan=" + PAN + "&instrument=1"), {
  panRef: PAN,
  hash: "#tax?instrument=1",
});
assert.deepEqual(splitPanFromHash("#tax?%50%41%4e=" + PAN + "&instrument=1"), {
  panRef: PAN,
  hash: "#tax?instrument=1",
});
assert.deepEqual(splitPanFromHash("#tax?pan=" + PAN + "&PAN=" + PAN2), {
  panRef: PAN,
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
// A full URL supplied as a pathname is still a same-origin path.
assert.equal(buildSameOriginUrl("http://evil.com/x", "", "", origin), "/http://evil.com/x");
"""


def test_frontend_pan_and_url_helpers() -> None:
    node = shutil.which("node")
    assert node is not None, "node is required to test the frontend helpers"
    result = subprocess.run(
        [node, "--input-type=module", "-e", SCRIPT],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
